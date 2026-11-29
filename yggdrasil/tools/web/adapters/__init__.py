"""Site adapters: official APIs and raw sources for sites whose pages read badly. :func:`adapter_for` finds the one
for a URL; :func:`unhashed` first undoes the hash routes some sites link with."""

import re
from urllib.parse import quote

import httpx

from yggdrasil.tools import x
from yggdrasil.tools.web.adapters import (
    bilibili,
    bluesky,
    crates,
    cve,
    discourse,
    douyin,
    github,
    hackernews,
    huggingface,
    lobsters,
    msn,
    netease,
    npm,
    polymarket,
    pypi,
    reddit,
    scholar,
    stackexchange,
    statuspage,
    steam,
    tangled,
    telegram,
    tieba,
    ubuntu,
    v2ex,
    weibo,
    x_post,
    xiaohongshu,
    youtube,
)
from yggdrasil.tools.web.model import AdapterFn

# Exact host names, lower-case.
_BY_HOST: dict[str, AdapterFn] = {
    **dict.fromkeys(("b23.tv", "www.b23.tv", "bili2233.cn"), bilibili.short_link),
    **dict.fromkeys(("www.bilibili.com", "bilibili.com", "m.bilibili.com", "t.bilibili.com"), bilibili.page),
    **dict.fromkeys(x.HOSTS, x_post.post),
    **dict.fromkeys(("github.com", "www.github.com"), github.page),
    **dict.fromkeys(("tangled.org", "tangled.sh"), tangled.blob),
    "news.ycombinator.com": hackernews.item,
    **dict.fromkeys(("lobste.rs", "www.lobste.rs"), lobsters.story),
    **dict.fromkeys(("t.me", "telegram.me", "www.t.me"), telegram.post),
    **dict.fromkeys(("www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"), youtube.video),
    **dict.fromkeys(("ubuntu.com", "www.ubuntu.com"), ubuntu.cve),
    **dict.fromkeys(("huggingface.co", "www.huggingface.co", "hf.co"), huggingface.repo),
    **dict.fromkeys(("www.msn.com", "msn.com"), msn.article),
    **dict.fromkeys(scholar.HOSTS, scholar.paper),
    **dict.fromkeys(("doi.org", "dx.doi.org", "www.doi.org"), scholar.doi_link),
    **dict.fromkeys(("www.npmjs.com", "npmjs.com"), npm.package),
    **dict.fromkeys(("pypi.org", "www.pypi.org"), pypi.project),
    **dict.fromkeys(("crates.io", "www.crates.io"), crates.crate),
    **dict.fromkeys(stackexchange.HOSTS, stackexchange.question),
    **dict.fromkeys(("polymarket.com", "www.polymarket.com"), polymarket.event),
    **dict.fromkeys(("www.cve.org", "cve.org"), cve.record),
    **dict.fromkeys(reddit.HOSTS, reddit.post),
    **dict.fromkeys(v2ex.HOSTS, v2ex.topic),
    "store.steampowered.com": steam.app,
    "bsky.app": bluesky.page,
    **dict.fromkeys(tieba.HOSTS, tieba.thread),
    **dict.fromkeys(weibo.HOSTS, weibo.post),
    **dict.fromkeys(netease.HOSTS, netease.page),
    **dict.fromkeys(xiaohongshu.HOSTS, xiaohongshu.note),
    **dict.fromkeys(xiaohongshu.SHORT_LINK_HOSTS, xiaohongshu.short_link),
    **dict.fromkeys(douyin.HOSTS, douyin.video),
    **dict.fromkeys(douyin.SHORT_LINK_HOSTS, douyin.short_link),
}
# Sites that give every community a subdomain; tried on hosts without a host adapter.
_BY_SUFFIX: list[tuple[str, AdapterFn]] = [
    (stackexchange.HOST_SUFFIX, stackexchange.question),
    (scholar.HOST_SUFFIX, scholar.paper),
]
# URL paths of hosted platforms, which serve their customers' own domains; tried last.
_BY_PATH: list[tuple[re.Pattern[str], AdapterFn]] = [
    (statuspage.INCIDENT_PATH_RE, statuspage.incident),
    (discourse.TOPIC_PATH_RE, discourse.topic),
]
# Sites whose share links carry the page after "#" (music.163.com/#/song?id=1) and serve the same page at that path.
_HASH_ROUTED = frozenset({"music.163.com"})


def adapter_for(url: httpx.URL) -> AdapterFn | None:
    """The adapter that reads ``url``, or ``None`` for the generic path."""
    host = url.host.lower()
    if (adapter := _BY_HOST.get(host)) is not None:
        return adapter
    if (adapter := next((fn for suffix, fn in _BY_SUFFIX if host.endswith(suffix)), None)) is not None:
        return adapter
    return next((fn for pattern, fn in _BY_PATH if pattern.match(url.path)), None)


def unhashed(url: str) -> str:
    """``url`` with its hash route as the path, on the sites that link that way; any other URL as it is. Without
    this the route is a fragment, which no request and no adapter ever sees."""
    head, sep, route = url.strip().partition("#/")
    if not sep:
        return url
    route, mark, fragment = route.partition("#")
    try:
        base = httpx.URL(head)
        if base.host.lower() not in _HASH_ROUTED or base.path not in ("", "/"):
            return url
        # Quoted here: a pasted route may hold Chinese text, which a raw path cannot.
        return str(base.copy_with(raw_path=("/" + quote(route, safe="/?&=%:@,+;")).encode())) + mark + fragment
    except (httpx.InvalidURL, UnicodeError):
        return url


__all__ = ["adapter_for", "unhashed"]
