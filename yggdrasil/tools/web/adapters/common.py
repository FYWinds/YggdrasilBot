"""Helpers shared by the site adapters: China time, counts, sizes and durations, main and secondary requests,
transcripts, raw source files and HTML fragments."""

import asyncio
import json
import re
from collections.abc import Awaitable, Iterable
from datetime import UTC, datetime, timedelta, timezone
from html import unescape
from typing import Any

import httpx

from yggdrasil.core.log import LOGGER
from yggdrasil.tools.docs import parse_document
from yggdrasil.tools.errors import ToolError
from yggdrasil.tools.web.model import MAX_HTML_BYTES, AdapterResult, Extracted, read_capped

CN_TZ = timezone(timedelta(hours=8))


def fmt_duration(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def cn_count(value: int) -> str:
    if value >= 100_000_000:
        return f"{value / 100_000_000:.1f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def fmt_size(size: int) -> str:
    for unit, scale in (("MB", 1024 * 1024), ("KB", 1024)):
        if size >= scale:
            return f"{size / scale:.1f} {unit}"
    return f"{size} B"


async def main_response(request: Awaitable[httpx.Response], what: str) -> httpx.Response | None:
    """Await an adapter's main request: the response whatever its status, so the adapter can tell "does not exist"
    (a 404) from "unavailable"; ``None`` on a network error, which sends the URL to the generic path."""
    try:
        return await request
    except (httpx.HTTPError, ToolError) as exc:
        LOGGER.warning("{} failed: {!r}", what, exc)
        return None


async def optional_get(request: Awaitable[httpx.Response], what: str) -> httpx.Response | None:
    """Await a request for secondary content (comments, subtitles, READMEs): the response if it is a 200, else
    ``None``. Network errors are logged, never raised: they must not lose the page already read."""
    try:
        resp = await request
    except (httpx.HTTPError, ToolError) as exc:
        LOGGER.warning("{} failed: {!r}", what, exc)
        return None
    return resp if resp.status_code == 200 else None


async def optional_json(request: Awaitable[httpx.Response], what: str) -> Any:
    """:func:`optional_get`, decoded as JSON (``None`` if it is not JSON)."""
    resp = await optional_get(request, what)
    if resp is None:
        return None
    try:
        return resp.json()
    except (ValueError, RecursionError):  # not JSON, or nested too deep to decode
        LOGGER.warning("{} answered non-JSON", what)
        return None


async def capped_json(
    client: httpx.AsyncClient,
    url: httpx.URL,
    limit: int,
    what: str,
    *,
    params: httpx.QueryParams | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """``url`` decoded as JSON, reading at most ``limit`` bytes; ``None`` unless that is a whole JSON answer with
    status 200. For adapters that run on any host, where the answer may be anything of any size."""
    try:
        async with client.stream("GET", url, params=params, headers=headers) as resp:
            if resp.status_code != 200:
                return None
            data, capped = await read_capped(resp.aiter_bytes(), limit)
    except (httpx.HTTPError, ToolError) as exc:
        LOGGER.warning("{} failed: {!r}", what, exc)
        return None
    if capped:
        return None
    try:
        return json.loads(data)
    except (ValueError, RecursionError):  # not JSON, or nested too deep to decode
        return None


_TRANSCRIPT_PARAGRAPH_S = 60


def transcript(cues: Iterable[tuple[float, str]]) -> str:
    """Timed subtitle lines as paragraphs of about a minute, each led by its start time."""
    paragraphs: list[str] = []
    texts: list[str] = []
    start = 0.0
    for at, raw in cues:
        if not (line := " ".join(raw.split())):
            continue
        if texts and at - start >= _TRANSCRIPT_PARAGRAPH_S:
            paragraphs.append(f"[{fmt_duration(int(start))}] {' '.join(texts)}")
            texts = []
        if not texts:
            start = at
        texts.append(line)
    if texts:
        paragraphs.append(f"[{fmt_duration(int(start))}] {' '.join(texts)}")
    return "\n\n".join(paragraphs)


def no_transcript(why: str) -> str:
    return f"（{why}，只有标题和简介，无法得知视频里具体说了什么）"


async def raw_file(
    client: httpx.AsyncClient, raw: str, title: str, via: str, headers: dict[str, str] | None = None
) -> AdapterResult:
    """A source file from its raw URL, read like a document link; ``None`` (generic path) when it is not there."""
    resp = await client.get(raw, headers=headers)
    if resp.status_code != 200 or len(resp.content) > MAX_HTML_BYTES:
        return None
    doc = await asyncio.to_thread(parse_document, resp.content, raw.rsplit("/", 1)[-1])
    return Extracted(raw, title, doc.text, via, capped=doc.truncated)


def cn_time(moment: datetime) -> str:
    """``moment`` in China time, labelled: models otherwise mix it up with the UTC times of other pages."""
    return f"{cn_minute(moment)}（北京时间）"


def cn_minute(moment: datetime) -> str:
    """``moment`` in China time without the label, for a card."""
    return f"{moment.astimezone(CN_TZ):%Y-%m-%d %H:%M}"


def cn_datetime(stamp: object) -> str:
    """An API timestamp (ISO 8601; UTC when it names no zone) in China time, ``未知时间`` when it is not one."""
    try:
        moment = datetime.fromisoformat(str(stamp)) if stamp else None
        return cn_time(moment if moment.tzinfo else moment.replace(tzinfo=UTC)) if moment else "未知时间"
    except (ValueError, OverflowError):  # not a date, or one at the edge of the calendar
        return "未知时间"


# Conversion to Markdown is quadratic in the length of a list: 100 KB of list items take about 2 s.
_FRAGMENT_MAX_CHARS = 100_000
_BLOCK_END_RE = re.compile(r"</(?:p|div|li|tr|h[1-6]|pre|blockquote)>|<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^<>]*>")


def fragment_text(html: str) -> str:
    """Markdown text of an HTML fragment (comment bodies, post text, READMEs). A fragment that is huge, or that the
    converter chokes on, comes back as plain text."""
    from markdownify import markdownify

    text = None
    if len(html) <= _FRAGMENT_MAX_CHARS:
        try:
            text = markdownify(
                html, heading_style="ATX", strip=["img"], escape_underscores=False, escape_asterisks=False
            )
        except (ValueError, RecursionError):  # <ol start="½">, or nesting past the recursion limit
            LOGGER.warning("html fragment of {} chars did not convert to markdown", len(html))
    if text is None:
        text = unescape(_TAG_RE.sub("", _BLOCK_END_RE.sub("\n", html)))
    return re.sub(r"\n{3,}", "\n\n", text).strip()
