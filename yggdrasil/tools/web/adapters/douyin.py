"""Douyin: a video's or picture post's caption, numbers and pictures from the data its share page embeds."""

import asyncio
import json
import re
from datetime import UTC, datetime

import httpx

from yggdrasil.tools.errors import ToolError
from yggdrasil.tools.web.adapters.common import cn_count, cn_time, fmt_duration, main_response
from yggdrasil.tools.web.model import MAX_HTML_BYTES, AdapterResult, Extracted

HOSTS = ("www.iesdouyin.com", "www.douyin.com", "m.douyin.com")
SHORT_LINK_HOSTS = ("v.douyin.com",)
_SHORT_PATH_RE = re.compile(r"^/[0-9A-Za-z_-]{1,32}/?$")
_SHARE_PATH_RE = re.compile(r"^/share/(video|note|slides)/(\d{1,20})/?$")
_ITEM_PATH_RE = re.compile(r"^/(?:share/(video|note|slides)|(video|note))/(\d{1,20})/?$")
# The share page is the mobile one: it renders the post's data into the page for phones.
_PAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Mobile/15E148 Safari/604.1"
    )
}
# A visitor without the site's anonymous ``ttwid`` cookie gets the page without the post; one of its first answers
# sets the cookie, and the next one carries the post.
_PAGE_TRIES = 3
_ROUTER_DATA_RE = re.compile(r"window\._ROUTER_DATA\s*=\s*(?=\{)")
_COUNTS = (("点赞", "digg_count"), ("评论", "comment_count"), ("收藏", "collect_count"), ("分享", "share_count"))
_MAX_COUNT = 10**15
_MAX_IMAGES = 4
_MAX_REASON_CHARS = 100
_SITE_DOMAINS = ("douyin.com", "iesdouyin.com")


async def short_link(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    """The share page a v.douyin.com link redirects to, without the sharer's tracking query."""
    if not _SHORT_PATH_RE.match(url.path):
        return None
    resp = await main_response(client.get(url, follow_redirects=False), "douyin short link")
    if resp is None or not resp.is_redirect or not (location := resp.headers.get("location")):
        return None
    target = resp.url.join(location)
    if target.host in ("www.douyin.com", "douyin.com") and target.path in ("", "/"):
        # Douyin sends short links that lead nowhere (expired, mistyped, or to a removed post) to its home page.
        raise ToolError("这个抖音短链接已经失效（抖音把它跳到了首页）：可能过期了、复制错了，或者作品已被删除")
    host = target.host.lower()
    on_site = any(host == domain or host.endswith(f".{domain}") for domain in _SITE_DOMAINS)
    match = _SHARE_PATH_RE.match(target.path) if on_site else None
    if match is None:
        return str(target)  # a user page, a live room, another site: the generic path reads it
    return f"https://www.iesdouyin.com/share/{match.group(1)}/{match.group(2)}/"


async def video(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    """A video or picture post from the data its share page embeds; ``None`` for other pages."""
    match = _ITEM_PATH_RE.match(url.path)
    if match is None:
        return None
    kind, item_id = match.group(1) or match.group(2), match.group(3)
    share = f"https://www.iesdouyin.com/share/{kind}/{item_id}/"
    info = None
    for _ in range(_PAGE_TRIES):
        resp = await main_response(client.get(share, headers=_PAGE_HEADERS), "douyin share page")
        if resp is None or resp.status_code != 200 or len(resp.content) > MAX_HTML_BYTES:
            return None
        data = await asyncio.to_thread(router_data, resp.text)
        if data is None:
            return None  # a captcha or challenge page
        if (info := video_info(data)) is not None:
            break
    if info is None:
        return None
    items = [item for item in _list(info.get("item_list")) if isinstance(item, dict)]
    if not items:
        if (reason := _filtered(info)) is not None:
            raise ToolError(reason)
        return None
    item = items[0]
    author = _text(_dict(item.get("author")).get("nickname")).strip() or "未知作者"
    pictures = _list(item.get("images"))
    return Extracted(
        f"https://www.douyin.com/{'note' if pictures else 'video'}/{item_id}",
        f"{author} 的抖音{'图文' if pictures else '视频'}",
        format_douyin(item),
        "douyin",
        images=_images(item)[:_MAX_IMAGES],
    )


def router_data(html: str) -> object:
    """The page's ``window._ROUTER_DATA``; ``None`` when it has none."""
    match = _ROUTER_DATA_RE.search(html)
    if match is None:
        return None
    try:
        return json.JSONDecoder().raw_decode(html, match.end())[0]
    except (ValueError, RecursionError):
        return None


def video_info(data: object) -> dict | None:
    """The post's answer in the router data. Its loader is named after the page (``video_(id)/page``,
    ``note_(id)/page``, ...), and a page served without the post has no answer in it."""
    for loader in _dict(_dict(data).get("loaderData")).values():
        if isinstance(info := _dict(loader).get("videoInfoRes"), dict):
            return info
    return None


def _filtered(info: dict) -> str | None:
    """Why the post is not shown (deleted, private, under review), when the answer says so."""
    for entry in _list(info.get("filter_list")):
        entry = _dict(entry)
        reason = _text(entry.get("notice")).strip() or _text(entry.get("detail_msg")).strip()
        if reason:
            return f"这个抖音作品看不了：{reason[:_MAX_REASON_CHARS]}"
        if entry:
            return "这个抖音作品已被删除或不公开"
    return None


def format_douyin(item: dict) -> str:
    """Facts, caption and music of a post, then what could not be read."""
    pictures = _list(item.get("images"))
    facts = [f"作者 {_text(_dict(item.get('author')).get('nickname')).strip() or '未知'}"]
    if when := _when(item.get("create_time")):
        facts.append(cn_time(when))
    if not pictures and (seconds := _seconds(_dict(item.get("video")).get("duration"))):
        facts.append(f"时长 {fmt_duration(seconds)}")
    stats = _dict(item.get("statistics"))
    facts += [f"{label} {cn_count(n)}" for label, key in _COUNTS if (n := _count(stats.get(key))) is not None]
    lines = [" · ".join(facts), "", _text(item.get("desc")).strip() or "（没有文字说明）", ""]
    if warning := _text(_dict(item.get("risk_infos")).get("content")).strip():
        lines.append(f"（{warning}）")
    music = _dict(item.get("music"))
    if song := _text(music.get("title")).strip():
        singer = _text(music.get("author")).strip()
        lines.append(f"背景音乐：{song}" + (f" - {singer}" if singer and singer not in song else ""))
    attached = min(len(_images(item)), _MAX_IMAGES)
    if pictures:
        lines.append(f"图文作品，图片 {len(pictures)} 张{_attached(len(pictures), attached)}")
        lines.append("只读到了文字说明和数据，评论没有读到。")
    else:
        if attached:
            lines.append("视频封面附在后面（图 1）。")
        lines.append("只读到了文字说明和数据：看不到视频画面，也听不到视频里说了什么，评论也没有读到。")
    return "\n".join(lines)


def _attached(count: int, attached: int) -> str:
    """Which of a post's ``count`` pictures come with the text."""
    if not attached:
        return "，没能取到图片地址，看不到图里的内容。"
    refs = "图 1" if attached == 1 else f"图 1 到图 {attached}"
    which = "附在后面" if attached == count else f"前 {attached} 张附在后面"
    return f"，{which}（{refs}），图里的内容要看图才知道。"


def _images(item: dict) -> list[str]:
    """A picture post's pictures, or a video's cover."""
    pictures = _list(item.get("images"))
    sources = pictures or [_dict(item.get("video")).get("cover")]
    return [url for source in sources if (url := _image(source))]


def _image(source: object) -> str:
    """One HTTPS address of an image, a JPEG one when there is one."""
    urls = [u for u in _list(_dict(source).get("url_list")) if isinstance(u, str) and u.startswith("https://")]
    urls = [u for u in urls if len(u) <= 2048]
    return next((u for u in urls if ".jpeg?" in u or ".jpg?" in u), urls[0] if urls else "")


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < _MAX_COUNT else None


def _seconds(milliseconds: object) -> int:
    if isinstance(milliseconds, bool) or not isinstance(milliseconds, int | float):
        return 0
    return round(milliseconds / 1000) if 0 < milliseconds < _MAX_COUNT else 0


def _when(stamp: object) -> datetime | None:
    """An epoch timestamp in seconds; ``None`` when it is not one."""
    if isinstance(stamp, bool) or not isinstance(stamp, int) or not 0 < stamp < _MAX_COUNT:
        return None
    try:
        return datetime.fromtimestamp(stamp, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""
