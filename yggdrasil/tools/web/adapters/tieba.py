"""Baidu Tieba: a page of a thread's floors from the mobile site's JSON endpoint, which serves logged-out visitors."""

import asyncio
import json
import re
from datetime import datetime
from html import unescape

import httpx

from yggdrasil.tools.errors import ToolError
from yggdrasil.tools.web.adapters.common import (
    CN_TZ,
    cn_count,
    cn_time,
    fmt_duration,
    main_response,
    optional_get,
)
from yggdrasil.tools.web.model import AdapterResult, Extracted

HOSTS = ("tieba.baidu.com", "c.tieba.baidu.com", "wapp.baidu.com")
_THREAD_PATH_RE = re.compile(r"/p/(\d{1,20})/?")
_PAGE_RE = re.compile(r"\d{1,6}")
_POST_ID_RE = re.compile(r"\d{1,20}")
_PB_DATA = "https://tieba.baidu.com/mg/p/getPbData"
_LINK = "https://tieba.baidu.com/p"
# The endpoint belongs to the mobile site: it is made for (and was observed with) a phone browser.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.0 Mobile/15E148 Safari/604.1"
    )
}
_PAGE_SIZE = 30
# 320002: 主题不存在 (deleted or never existed); 340001: the mobile page's script reads it as hidden or deleted.
_GONE_CODES = frozenset({320002, 340001})
_MAX_BODY_BYTES = 4 * 1024 * 1024
_MAX_FLOORS = 50
_MAX_PARTS = 2000
_MAX_SUB_POSTS = 3
_MAX_IMAGES = 4
_MAX_COUNT = 10**15
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_REPLY_PREFIX = "回复："


async def thread(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    """A page of a thread (``?pn=``), its floors with their first replies; ``?see_lz=1`` keeps the poster's floors."""
    match = _THREAD_PATH_RE.fullmatch(url.path)
    if match is None:
        return None
    tid = str(int(match.group(1)))
    raw_page = url.params.get("pn", "")
    page = max(1, int(raw_page)) if _PAGE_RE.fullmatch(raw_page) else 1
    only_poster = url.params.get("see_lz") == "1"
    raw_pid = url.params.get("pid", "")
    linked = int(raw_pid) if _POST_ID_RE.fullmatch(raw_pid) else None
    main = main_response(client.get(_PB_DATA, params=_params(tid, page, _PAGE_SIZE), headers=_HEADERS), "tieba thread")
    if page == 1:
        resp, head_resp = await main, None
    else:
        # Later pages do not carry the first floor: its title and poster come from a one-floor read of page 1.
        head = optional_get(client.get(_PB_DATA, params=_params(tid, 1, 1), headers=_HEADERS), "tieba first floor")
        resp, head_resp = await asyncio.gather(main, head)
    if resp is None or resp.status_code != 200:
        return None  # 403 with an empty body when rate limited
    errno, data = await asyncio.to_thread(_answer, resp)
    if errno in _GONE_CODES:
        raise ToolError("这个贴吧帖子不存在、已被删除或被隐藏")
    if errno != 0 or not isinstance(data, dict) or not _list(data.get("post_list")):
        return None  # risk control, a login or captcha page, or an answer of another shape
    head_data = (await asyncio.to_thread(_answer, head_resp))[1] if head_resp is not None else None
    first = _first_floor(data if page == 1 else head_data)
    text = format_tieba(data, first, page, only_poster, tid, linked=linked)
    title = _thread_title(data, first) or f"贴吧帖子 {tid}"
    forum = _text(_dict(data.get("forum")).get("name"))
    query = "?see_lz=1" if only_poster else ""
    if page > 1:
        query += f"{'&' if query else '?'}pn={page}"
    images = _floor_images(first) if page == 1 else []
    return Extracted(f"{_LINK}/{tid}{query}", f"{title} - {forum}吧" if forum else title, text, "tieba", images=images)


def _params(tid: str, page: int, size: int) -> dict[str, str | int]:
    return {
        "kz": tid,
        "obj_param2": "chrome",
        "format": "json",
        "eqid": "",
        "refer": "",
        "pn": page,
        "rn": size,
    }


def _answer(resp: httpx.Response) -> tuple[int | None, object]:
    """``errno`` and ``data`` of an answer; no errno when it is not one (too large, not JSON)."""
    if len(resp.content) > _MAX_BODY_BYTES:
        return None, None
    try:
        payload = json.loads(resp.content)
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    errno = payload.get("errno")
    return (errno if isinstance(errno, int) and not isinstance(errno, bool) else None), payload.get("data")


def format_tieba(
    data: dict, first: dict | None, page: int, only_poster: bool, tid: str, *, linked: int | None = None
) -> str:
    """Title, facts and the floors of one page; ``first`` is the thread's first floor (it names the poster), when
    it could be read; ``linked`` is the post id of the floor the link pointed at (``?pid=``)."""
    forum = _text(_dict(data.get("forum")).get("name"))
    info = _dict(data.get("thread"))
    paging = _dict(data.get("page"))
    total = _count(paging.get("total_page"))
    poster = _dict(first.get("author")) if first else {}
    facts = [f"{forum}吧"] if forum else []
    facts.append(f"楼主 {_name(poster)}" if poster else "楼主未知")
    if first and (when := _when(first.get("time"))):
        facts.append(f"发帖 {cn_time(when)}")
    if (replies := _count(info.get("reply_num"))) is not None:
        facts.append(f"{cn_count(replies)} 条回复")
    if total and page > total:
        facts.append(f"共 {total} 页")
    else:
        facts.append(f"第 {page}/{total} 页" if total else f"第 {page} 页")
    lines = [_thread_title(data, first) or f"贴吧帖子 {tid}", " · ".join(facts)]
    floors = [p for p in _list(data.get("post_list"))[:_MAX_FLOORS] if isinstance(p, dict)]
    if total and page > total:
        lines += ["", f"（这个帖子只有 {total} 页，没有第 {page} 页；下面是接口给出的最后几楼）"]
    if only_poster:
        if poster:
            floors = [p for p in floors if _same_user(_dict(p.get("author")), poster)]
            lines += [
                "",
                f"（只看楼主：贴吧的“只看楼主”分页读不到，这里是全部楼层第 {page} 页中楼主发的 {len(floors)} 层，"
                "和网页上“只看楼主”的这一页不是同一批）",
            ]
        else:
            lines += ["", "（没读到楼主是谁，“只看楼主”没法筛选，这里是这一页的全部楼层）"]
    if linked is not None:
        target = next((p for p in floors if _count(p.get("id")) == linked), None)
        if target is not None:
            number = _count(target.get("floor"))
            which = f"第 {number} 楼" if number is not None else "这一页里的一楼"
            lines += ["", f"（链接指向的是{which}，下面标了【链接指向这一楼】）"]
        else:
            where = f"第 {page}/{total} 页" if total else f"第 {page} 页"
            lines += [
                "",
                f"（链接指向帖子里的某一楼（或楼里的一条回复），这里是全部楼层的{where}；"
                f"那一楼可能在别的页，用 {_LINK}/{tid}?pn=<页码> 翻页）",
            ]
    lines += ["", "楼层（时间为北京时间）："]
    if not floors:
        lines += ["", "（这一页没有楼主的发言）" if only_poster else "（这一页没有楼层）"]
    for post in floors:
        lines += ["", _floor(post, poster, linked)]
    if total and page < total:
        query = "see_lz=1&" if only_poster else ""
        lines += ["", f"（共 {total} 页，每页 {_PAGE_SIZE} 楼；下一页：{_LINK}/{tid}?{query}pn={page + 1}）"]
    return "\n".join(lines)


def _floor(post: dict, poster: dict, linked: int | None = None) -> str:
    author = _dict(post.get("author"))
    floor = _count(post.get("floor"))
    head = f"#{floor if floor is not None else '?'} {_name(author)}"
    if poster and _same_user(author, poster):
        head += "（楼主）"
    if linked is not None and _count(post.get("id")) == linked:
        head += "【链接指向这一楼】"
    if when := _when(post.get("time")):
        head += f" · {when:%Y-%m-%d %H:%M}"
    body = _content(post.get("content")) or "（没有文字）"
    lines = [head, body]
    count = _count(post.get("sub_post_number"))
    subs = [s for s in _list(post.get("sub_post_list"))[:_MAX_SUB_POSTS] if isinstance(s, dict)]
    if count and not subs:
        lines.append(f"楼中楼 {count} 条（内容没有读到）")
    elif count:
        lines.append(f"楼中楼 {count} 条" + (f"，这里显示前 {len(subs)} 条：" if len(subs) < count else "："))
        for sub in subs:
            line = " ".join(_content(sub.get("content")).split()) or "（没有文字）"
            lines.append(f"  ↳ {_name(_dict(sub.get('author')))}：{line}")
    return "\n".join(lines)


def _content(parts: object) -> str:
    """The typed parts of a post as text: links as their URL, pictures, videos and voice as markers."""
    out: list[str] = []
    for part in _list(parts)[:_MAX_PARTS]:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        text = _text(part.get("text"))
        if kind == 0:  # text, with <br/> for line breaks
            out.append(unescape(_BR_RE.sub("\n", text)))
        elif kind == 1:  # link: the text is often "网页链接" or a site name
            link = _text(part.get("link"))
            if not link.startswith(("http://", "https://")):
                out.append(text)
            elif text and text not in (link, "网页链接"):
                out.append(f"{text}（{link}）")
            else:
                out.append(link)
        elif kind in (2, 11):  # emoticon: ``c`` is its name, ``text`` the image's file name
            if name := _text(part.get("c")):
                out.append(f"[{name}]")
        elif kind in (3, 20):
            out.append("[图片]")
        elif kind == 5:
            seconds = _count(part.get("during_time"))
            out.append(f"[视频{' ' + fmt_duration(seconds) if seconds else ''}，内容读不到]")
        elif kind == 10:
            out.append("[语音，内容读不到]")
        else:  # @mentions (4), phone numbers (9), topics (18) and later kinds that carry text
            out.append(text)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def _first_floor(data: object) -> dict | None:
    posts = _list(_dict(data).get("post_list"))
    first = posts[0] if posts else None
    return first if isinstance(first, dict) and first.get("floor") == 1 else None


def _thread_title(data: dict, first: dict | None) -> str:
    """The first floor's title; later floors carry it as ``回复：<title>``."""
    if first and (title := _text(first.get("title")).strip()):
        return title
    for post in _list(data.get("post_list"))[:_MAX_FLOORS]:
        title = _text(_dict(post).get("title")).strip()
        if title.startswith(_REPLY_PREFIX) and (title := title.removeprefix(_REPLY_PREFIX).strip()):
            return title
    return ""


def _floor_images(first: dict | None) -> list[str]:
    images: list[str] = []
    for part in _list(first.get("content")) if first else []:
        if len(images) >= _MAX_IMAGES:
            break
        if not isinstance(part, dict) or part.get("type") != 3:
            continue
        # ``origin_src`` (full size) is sometimes empty or just the file size.
        for key in ("origin_src", "src"):
            src = _text(part.get(key))
            if src.startswith(("http://", "https://")):
                images.append(src)
                break
    return images


def _name(author: dict) -> str:
    """The nickname the site shows, else the user name."""
    for key in ("show_nickname", "name_show", "name"):
        if name := _text(author.get(key)).strip():
            return name
    return "未知用户"


def _same_user(author: dict, poster: dict) -> bool:
    uid, poster_id = _count(author.get("id")), _count(poster.get("id"))
    if uid is not None and poster_id is not None:
        return uid == poster_id
    name = _text(author.get("name_show"))
    return bool(name) and name == _text(poster.get("name_show"))


def _when(stamp: object) -> datetime | None:
    """An epoch timestamp in China time; ``None`` when it is not one."""
    if (seconds := _count(stamp)) is None or not seconds:
        return None
    try:
        return datetime.fromtimestamp(seconds, CN_TZ)
    except (OverflowError, OSError, ValueError):
        return None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < _MAX_COUNT else None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""
