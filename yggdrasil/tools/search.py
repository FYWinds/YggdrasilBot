"""Web search: one function per backend kind, plus the provider pool behind the ``web_search`` tool.

Providers are admin-configured (dashboard), so their URLs are trusted and get no SSRF guard. The ``x`` kind holds
the X API token for ``search_x`` / ``read_x`` (``yggdrasil.tools.x``) and the ``grok`` kind the xAI key for
``search_x`` (``yggdrasil.tools.grok``); neither is part of the ``web_search`` pool.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypeIs

import httpx

from yggdrasil.core.errors import ToolError
from yggdrasil.core.log import LOGGER
from yggdrasil.core.metrics import SEARCH_REQUESTS
from yggdrasil.core.runtime import SearchProviderInfo
from yggdrasil.core.schema import Hit
from yggdrasil.core.telemetry import TRACER
from yggdrasil.tools import grok, x
from yggdrasil.tools.quota import reserve_quota
from yggdrasil.tools.shapes import as_dict, as_list, as_text

WEB_KINDS = ("searxng", "exa", "deepseek")
DEFAULT_BASE_URLS = {
    "exa": "https://api.exa.ai",
    "deepseek": "https://api.deepseek.com",
    "x": "https://api.x.com",
    "grok": "https://api.x.ai",
}
type TimeRange = Literal["day", "week", "month", "year"]  # pages published within the last ...
_TIME_RANGE_DAYS: dict[TimeRange, int] = {"day": 1, "week": 7, "month": 31, "year": 366}
_SNIPPET_CHARS = 300
# Exa highlights and DeepSeek summaries are written for models: worth more room than SearXNG's engine snippets.
_LONG_SNIPPET_CHARS = 600
_DEEPSEEK_MAX_QUERY = 128
_TIMEOUT = 15.0


class SearchBackendError(Exception):
    """One provider failed (network, HTTP status, bad payload); the pool moves on to the next."""


class QuotaUsedUp(SearchBackendError):
    """The provider's monthly limit is used up."""


async def web_search(
    query: str, providers: Sequence[SearchProviderInfo], *, n: int = 6, time_range: TimeRange | None = None
) -> list[Hit]:
    """Try enabled providers in priority order; the first one that returns hits wins.

    A provider is skipped when its monthly limit is used up, and passed over when it fails or
    returns nothing. No hits anywhere is an empty list; every provider failing is a ToolError.
    """
    query = query.strip()
    if not query:
        raise ToolError("搜索关键词不能为空")
    candidates = [p for p in providers if p.enabled and p.kind in WEB_KINDS]
    if not candidates:
        raise ToolError("没有可用的搜索源")
    any_answered = False
    with TRACER.start_as_current_span("tool.web_search") as span:
        for p in candidates:
            attrs = {"provider": p.name, "kind": p.kind}
            try:
                hits = await search_with(p, query, n=n, time_range=time_range)
            except QuotaUsedUp:
                SEARCH_REQUESTS.add(1, {**attrs, "outcome": "quota"})
                continue
            except SearchBackendError as e:
                LOGGER.warning("search provider {} failed: {}", p.name, e)
                SEARCH_REQUESTS.add(1, {**attrs, "outcome": "error"})
                continue
            any_answered = True
            SEARCH_REQUESTS.add(1, {**attrs, "outcome": "ok" if hits else "empty"})
            if hits:
                span.set_attribute("ygg.search.provider", p.name)
                return hits
    if any_answered:
        return []
    raise ToolError("搜索服务暂时不可用，请稍后再试")


async def search_with(p: SearchProviderInfo, query: str, *, n: int, time_range: TimeRange | None = None) -> list[Hit]:
    """Query a single provider; every call counts against its monthly limit. An ``x`` provider answers with X News
    stories, a ``grok`` provider with Grok's X search summary and the posts it cited."""
    if p.kind == "grok":  # counts the call itself
        return await _grok_hits(p, query)
    if not await reserve_quota(p):
        raise QuotaUsedUp("本月额度已用完")
    if p.kind == "x":
        return await _x_news_hits(p, query, n)
    if p.kind == "searxng":
        request, snippet = _searxng_request(p, query, time_range), _searxng_snippet
    elif p.kind == "exa":
        request, snippet = _exa_request(p, query, n, time_range), _exa_snippet
    elif p.kind == "deepseek":
        request, snippet = _deepseek_request(p, query, n, time_range), _deepseek_snippet
    else:
        raise SearchBackendError(f"unknown kind {p.kind!r}")
    request.extensions["timeout"] = httpx.Timeout(_TIMEOUT).as_dict()
    try:
        async with httpx.AsyncClient() as client:
            response = await client.send(request)
    except httpx.HTTPError as e:
        raise SearchBackendError(f"{type(e).__name__}: {e}") from e
    if response.status_code != 200:
        raise SearchBackendError(f"HTTP {response.status_code}: {response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as e:
        raise SearchBackendError("response is not JSON") from e
    return _hits(payload, n, snippet)


def _hits(payload: object, n: int, snippet: Callable[[dict[str, Any]], str]) -> list[Hit]:
    """At most ``n`` results of a JSON answer, each page once, in order."""
    hits: dict[str, Hit] = {}
    for item in map(as_dict, as_list(as_dict(payload).get("results"))):
        if _is_web_url(url := item.get("url")):
            hits.setdefault(
                _dedupe_key(url), Hit(title=_clean(item.get("title")) or url, url=url, snippet=snippet(item))
            )
    return list(hits.values())[:n]


async def _x_news_hits(p: SearchProviderInfo, query: str, n: int) -> list[Hit]:
    """X News stories of the last day as hits (the console's provider test)."""
    try:
        stories = await x.search_news(p, query, hours=24, n=n, counted=True)
    except ToolError as e:
        raise SearchBackendError(str(e)) from e
    return [Hit(title=s.name, url=s.url, snippet=_clip(s.summary, _LONG_SNIPPET_CHARS)) for s in stories]


async def _grok_hits(p: SearchProviderInfo, query: str) -> list[Hit]:
    """Grok's X search of the last day: the summary, then the cited posts (the console's provider test)."""
    try:
        answer = await grok.x_search(p, query, hours=24)
    except ToolError as e:
        raise SearchBackendError(str(e)) from e
    first = answer.citations[0] if answer.citations else ""
    summary = Hit(title="Grok 总结", url=first, snippet=_clip(answer.text, _LONG_SNIPPET_CHARS))
    return [summary, *(Hit(title=url, url=url) for url in answer.citations[1:])]


# --- SearXNG -----------------------------------------------------------------


def _searxng_request(p: SearchProviderInfo, query: str, time_range: TimeRange | None) -> httpx.Request:
    params = {"q": query, "format": "json", "language": str(p.params.get("language") or "zh-CN"), "pageno": "1"}
    if time_range:
        params["time_range"] = time_range
    return httpx.Request("GET", p.base_url + "/search", params=params)


def _searxng_snippet(item: dict[str, Any]) -> str:
    return _clip(_clean(item.get("content")), _SNIPPET_CHARS)


# --- Exa ---------------------------------------------------------------------


def _exa_request(p: SearchProviderInfo, query: str, n: int, time_range: TimeRange | None) -> httpx.Request:
    body: dict[str, object] = {
        "query": query,
        "type": str(p.params.get("type") or "auto"),
        "numResults": n,  # up to 10 cost the same
        "contents": {"highlights": True},
    }
    if time_range:
        start = datetime.now(UTC) - timedelta(days=_TIME_RANGE_DAYS[time_range])
        body["startPublishedDate"] = start.isoformat(timespec="seconds").replace("+00:00", "Z")
    headers = {"x-api-key": p.api_key or ""}
    return httpx.Request("POST", p.base_url + "/search", json=body, headers=headers)


def _exa_snippet(item: dict[str, Any]) -> str:
    highlights = " … ".join(_clean(h) for h in as_list(item.get("highlights")) if isinstance(h, str))
    return _dated(item.get("publishedDate"), highlights)


# --- DeepSeek ----------------------------------------------------------------


def _deepseek_request(p: SearchProviderInfo, query: str, n: int, time_range: TimeRange | None) -> httpx.Request:
    suffix = ""
    if time_range:
        start = datetime.now(UTC) - timedelta(days=_TIME_RANGE_DAYS[time_range])
        suffix = f" after:{start:%Y-%m-%d}"  # its query syntax; there is no date field
    body = {"query": query[: _DEEPSEEK_MAX_QUERY - len(suffix)] + suffix, "count": n}
    headers = {"Authorization": f"Bearer {p.api_key or ''}"}
    return httpx.Request("POST", p.base_url + "/v1/tools/search", json=body, headers=headers)


def _deepseek_snippet(item: dict[str, Any]) -> str:
    return _dated(item.get("date"), _clean(item.get("summary")) or _clean(item.get("snippet")))


# --- helpers -----------------------------------------------------------------


def _is_web_url(url: object) -> TypeIs[str]:
    return isinstance(url, str) and url.startswith(("http://", "https://"))


def _dedupe_key(url: str) -> str:
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return url
    host = parsed.host.lower().removeprefix("www.")
    path = parsed.path.rstrip("/") or "/"
    query = parsed.query.decode("ascii", errors="replace")
    return f"{host}{path}?{query}" if query else f"{host}{path}"


def _dated(published: object, text: str) -> str:
    """A long snippet after the day its page was published, when that is known."""
    day = as_text(published)[:10]
    return _clip(f"[{day}] {text}".strip() if len(day) == 10 else text, _LONG_SNIPPET_CHARS)


def _clean(value: object) -> str:
    return " ".join(as_text(value).split())


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
