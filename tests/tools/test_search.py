import json
from typing import Any

import httpx
import pytest

from tests.support.agent import run_ctx
from tests.support.routes import Routes
from yggdrasil.core.errors import ToolError
from yggdrasil.core.runtime import SearchProviderInfo
from yggdrasil.core.schema import Hit
from yggdrasil.runs.agent.tools import web
from yggdrasil.tools import search
from yggdrasil.tools.quota import reserve_quota
from yggdrasil.tools.search import web_search

SEARXNG_PAYLOAD = {
    "query": "原神",
    "results": [
        {
            "url": "https://ys.mihoyo.com/",
            "title": " 原神 官网 ",
            "content": "开放世界\n冒险游戏",
        },
        # Same page modulo scheme / www / trailing slash: deduplicated.
        {"url": "http://www.ys.mihoyo.com", "title": "dup", "content": ""},
        {"url": "javascript:alert(1)", "title": "bad", "content": ""},
        {
            "url": "https://zh.wikipedia.org/wiki/原神",
            "title": "原神 - 维基百科",
            "content": "x" * 500,
        },
        {"url": "https://example.com/a?id=1", "title": "A1", "content": ""},
        {"url": "https://example.com/a?id=2", "title": "A2", "content": ""},
    ],
}

EXA_PAYLOAD = {
    "results": [
        {
            "title": "Python 3.15 有什么新变化",
            "url": "https://docs.python.org/zh-cn/3.15/whatsnew/3.15.html",
            "publishedDate": "2026-10-09T00:00:00.000Z",
            "highlights": ["本文介绍了 Python 3.15\n的新增特性。", "lazy import ..."],
        },
        {"title": "", "url": "https://github.com/python/cpython", "highlights": ["y" * 1000]},
        {"title": "no url"},
    ],
    "costDollars": {"total": 0.007},
}


def _provider(
    kind: str, pid: int = 1, *, enabled: bool = True, limit: int | None = None, **params: Any
) -> SearchProviderInfo:
    base = "http://searxng:8080" if kind == "searxng" else search.DEFAULT_BASE_URLS[kind]
    key = None if kind == "searxng" else "k"
    return SearchProviderInfo(pid, f"{kind}{pid}", kind, base, key, enabled, pid, limit, params)


def _hosts(routes: Routes) -> list[str]:
    return [r.url.host for r in routes.seen]


async def test_searxng_parses_and_dedupes(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = Routes({"searxng": httpx.Response(200, json=SEARXNG_PAYLOAD)})
    routes.install(monkeypatch)
    hits = await web_search("原神", [_provider("searxng")], time_range="week")

    params = routes.seen[0].url.params
    assert routes.seen[0].url.path == "/search"
    assert (params["format"], params["language"], params["time_range"]) == ("json", "zh-CN", "week")
    assert [h.url for h in hits] == [
        "https://ys.mihoyo.com/",
        "https://zh.wikipedia.org/wiki/原神",
        "https://example.com/a?id=1",
        "https://example.com/a?id=2",
    ]
    assert hits[0] == Hit(title="原神 官网", url="https://ys.mihoyo.com/", snippet="开放世界 冒险游戏")
    assert len(hits[1].snippet) == 300
    assert hits[1].snippet.endswith("…")


async def test_exa_request_and_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = Routes({"api.exa.ai": httpx.Response(200, json=EXA_PAYLOAD)})
    routes.install(monkeypatch)
    hits = await web_search("Python 3.15", [_provider("exa")], n=4, time_range="day")

    request = routes.seen[0]
    body = json.loads(request.content)
    assert (request.method, request.url.path, request.headers["x-api-key"]) == ("POST", "/search", "k")
    assert (body["type"], body["numResults"], body["contents"]) == ("auto", 4, {"highlights": True})
    assert body["startPublishedDate"].endswith("Z")
    assert [h.url for h in hits] == [
        "https://docs.python.org/zh-cn/3.15/whatsnew/3.15.html",
        "https://github.com/python/cpython",
    ]
    assert hits[0].snippet == "[2026-10-09] 本文介绍了 Python 3.15 的新增特性。 … lazy import ..."
    assert hits[1].title == "https://github.com/python/cpython"  # falls back to the URL
    assert len(hits[1].snippet) == 600


async def test_deepseek_request_and_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "results": [
            {
                "title": "DeepSeek V4 发布",
                "url": "https://example.com/v4",
                "snippet": "short",
                "summary": "DeepSeek 发布了 V4\n模型。",
                "date": "2026-06-01T00:00:00+00:00",
            },
            {"title": "dup", "url": "http://www.example.com/v4/", "summary": "same page"},
            {"title": "", "url": "https://example.org/x", "snippet": "only a snippet", "date": None},
        ]
    }
    routes = Routes({"api.deepseek.com": httpx.Response(200, json=payload)})
    routes.install(monkeypatch)
    hits = await web_search("q" * 200, [_provider("deepseek")], n=5, time_range="week")

    request = routes.seen[0]
    body = json.loads(request.content)
    assert (request.url.path, request.headers["authorization"], body["count"]) == ("/v1/tools/search", "Bearer k", 5)
    # The date filter is query syntax, and the whole query stays within the API's 128 characters.
    query, _, date = body["query"].partition(" after:")
    assert (query, len(body["query"])) == ("q" * (128 - len(" after:") - len(date)), 128)
    assert date.startswith("20")
    assert [(h.title, h.snippet) for h in hits] == [
        ("DeepSeek V4 发布", "[2026-06-01] DeepSeek 发布了 V4 模型。"),
        ("https://example.org/x", "only a snippet"),
    ]


async def test_pool_falls_through_failure_and_empty_in_priority_order(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = Routes(
        {
            "api.exa.ai": httpx.Response(429, text="rate limited"),
            "empty": httpx.Response(200, json={"results": []}),
            "searxng": httpx.Response(200, json=SEARXNG_PAYLOAD),
        }
    )
    empty = SearchProviderInfo(2, "empty", "searxng", "http://empty", None, True, 2, None, {})
    routes.install(monkeypatch)
    hits = await web_search("q", [_provider("exa", 1), empty, _provider("searxng", 3)], n=1)
    assert _hosts(routes) == ["api.exa.ai", "empty", "searxng"]
    assert hits[0].url == "https://ys.mihoyo.com/"


async def test_pool_skips_disabled_exhausted_and_x_search_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = Routes({"searxng": httpx.Response(200, json=SEARXNG_PAYLOAD)})
    routes.install(monkeypatch)
    exhausted = _provider("exa", 1, limit=1)
    assert await reserve_quota(exhausted)
    providers = [exhausted, _provider("exa", 2, enabled=False), _provider("x", 3), _provider("grok", 4)]
    await web_search("q", [*providers, _provider("searxng", 5)])
    assert _hosts(routes) == ["searxng"]


async def test_no_results_anywhere_is_empty_but_all_failing_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = Routes({"searxng": httpx.Response(200, json={"results": None})})
    routes.install(monkeypatch)
    assert await web_search("q", [_provider("searxng")]) == []

    routes.answers = {"searxng": httpx.Response(200, text="<html>"), "api.exa.ai": httpx.Response(200, text="<html>")}
    with pytest.raises(ToolError):
        await web_search("q", [_provider("searxng"), _provider("exa", 2)])


@pytest.mark.parametrize(("query", "providers"), [("  ", [_provider("searxng")]), ("q", [])])
async def test_invalid_arguments_are_rejected_before_request(
    monkeypatch: pytest.MonkeyPatch, query: str, providers: list[SearchProviderInfo]
) -> None:
    routes = Routes()
    routes.install(monkeypatch)
    with pytest.raises(ToolError):
        await web_search(query, providers)
    assert routes.seen == []


async def test_the_model_can_ask_for_recent_pages_only(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    async def found(_query: str, _providers: Any, *, time_range: Any, **_: Any) -> list[Hit]:
        asked.append(time_range)
        return []

    monkeypatch.setattr(search, "web_search", found)
    assert "去掉 time_range" in str(await web.web_search(run_ctx(), "新闻", "week"))
    assert await web.web_search(run_ctx(), "新闻") == "没有搜索结果"
    assert asked == ["week", None]
