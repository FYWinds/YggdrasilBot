"""Steam store: an app's facts, price, review score and description from the store APIs, past the age gate."""

import asyncio
import json
import re
from datetime import UTC, datetime
from html import unescape

import httpx

from yggdrasil.tools.web.adapters.common import cn_count, cn_time, fragment_text, main_response, optional_json
from yggdrasil.tools.web.model import API_USER_AGENT, AdapterResult, Extracted

_STORE = "https://store.steampowered.com"
_APPDETAILS = f"{_STORE}/api/appdetails"
# The review summary: ``/appreviews/<id>?json=1`` redirects to the store front (seen from China), this does not.
_GET_ITEMS = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
_HEADERS = {"User-Agent": API_USER_AGENT}
_PATH_RE = re.compile(r"/(?:agecheck/)?app/(\d{1,18})(?:/[^/]+)?/?")
_MAX_COUNT = 10**15
_MAX_CATEGORIES = 12
_MAX_NAMES = 5
_MAX_LANGUAGES = 40
_MAX_REQUIREMENTS_CHARS = 1500
_MAX_NOTE_CHARS = 500

_TYPES = {
    "game": "游戏",
    "dlc": "DLC",
    "demo": "试玩版",
    "music": "原声音轨",
    "video": "视频",
    "mod": "模组",
    "episode": "剧集",
    "series": "系列",
    "hardware": "硬件",
    "application": "软件",
    "advertising": "广告",
}
_CONTENT_DESCRIPTORS = {
    1: "部分裸露或性内容",
    2: "频繁暴力或血腥",
    3: "成人色情内容",
    4: "频繁裸露或性内容",
    5: "一般成人内容",
}
_RATING_BOARDS = (("cadpa", "中国适龄提示"), ("esrb", "ESRB"), ("pegi", "PEGI"))
_CONTROLLER = {"full": "完整支持手柄", "partial": "部分支持手柄"}
_TAG_RE = re.compile(r"<[^<>]*>")
_LINE_BREAK_RE = re.compile(r"<br\s*/?>|</(?:li|p|div|h[1-6])>", re.IGNORECASE)
# Store descriptions embed looping clips, which would turn into links to video files.
_MEDIA_TAG_RE = re.compile(r"<(?:video|source)\b[^<>]*>", re.IGNORECASE)


async def app(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    """A store app page (also behind the age gate): the page varies by region and buries the facts."""
    match = _PATH_RE.fullmatch(url.path)
    if match is None:
        return None
    appid = int(match[1])
    # A game not sold in China answers ``success: false`` in the China store; the US store then gives its price.
    data, item = await asyncio.gather(_details(client, appid, "cn"), _store_item(client, appid, "CN"))
    region = ""
    if data is False:
        data, item = await asyncio.gather(_details(client, appid, "us"), _store_item(client, appid, "US"))
        region = "美区"
    if not isinstance(data, dict):
        return None
    appid = raw if isinstance(raw := data.get("steam_appid"), int) and 0 < raw < _MAX_COUNT else appid
    name = _clean(data.get("name")) or f"Steam 应用 {appid}"
    text = await asyncio.to_thread(format_steam, data, item, region)
    header = data.get("header_image")
    images = [header] if isinstance(header, str) and header.startswith("https://") else []
    return Extracted(f"{_STORE}/app/{appid}/", f"{name} - Steam", text, "steam", images=images)


async def _details(client: httpx.AsyncClient, appid: int, cc: str) -> dict | bool | None:
    """The app's ``data`` in the store of region ``cc``; ``False`` when the store says it has no such app there,
    ``None`` when the API is unavailable."""
    params = {"appids": str(appid), "l": "schinese", "cc": cc}
    resp = await main_response(client.get(_APPDETAILS, params=params, headers=_HEADERS), "steam appdetails")
    if resp is None or resp.status_code != 200:
        return None
    try:
        answer = resp.json()
    except (ValueError, RecursionError):
        return None
    entry = answer.get(str(appid)) if isinstance(answer, dict) else None
    if not isinstance(entry, dict):
        return None
    if entry.get("success") is False:
        return False
    return data if entry.get("success") is True and isinstance(data := entry.get("data"), dict) else None


async def _store_item(client: httpx.AsyncClient, appid: int, country: str) -> dict | None:
    """The store browse API's item: review summaries and the discount's end."""
    query = {
        "ids": [{"appid": appid}],
        "context": {"language": "schinese", "country_code": country},
        "data_request": {"include_reviews": True},
    }
    params = {"input_json": json.dumps(query)}
    answer = await optional_json(client.get(_GET_ITEMS, params=params, headers=_HEADERS), "steam store item")
    response = answer.get("response") if isinstance(answer, dict) else None
    items = response.get("store_items") if isinstance(response, dict) else None
    item = items[0] if isinstance(items, list) and items else None
    return item if isinstance(item, dict) and item.get("success") == 1 else None


def format_steam(data: dict, item: dict | None, region: str) -> str:
    """The appdetails ``data``, the browse API's ``item`` (``None`` when that request failed) and ``region``, the
    store the price is from when it is not the China one."""
    lines = [_clean(data.get("name")) or "Steam 应用"]
    facts = [_TYPES.get(kind, kind) if isinstance(kind := data.get("type"), str) and kind else "应用"]
    for label, key in (("开发商", "developers"), ("发行商", "publishers")):
        if names := _names(data.get(key)):
            facts.append(f"{label} {names}")
    facts += _release(data)
    facts += _price(data, item, region)
    facts += _reviews(item, data)
    lines.append(" · ".join(facts))
    if language_reviews := _review_summary(_dict(_dict(item).get("reviews")).get("summary_language_specific")):
        lines.append(f"简体中文评测：{language_reviews}")
    if (website := data.get("website")) and isinstance(website, str) and website.startswith(("https://", "http://")):
        lines.append(f"官网：{website}")
    lines += _labelled_lines(data)
    if short := _clean(data.get("short_description")):
        lines += ["", f"简介：{short}"]
    if requirements := _requirements(data.get("pc_requirements")):
        lines += ["", "最低配置（PC）：", requirements]
    about = data.get("about_the_game")
    if isinstance(about, str) and (about_text := _about(about)):
        lines += ["", "详细介绍：", "", about_text]
    return "\n".join(lines)


def _labelled_lines(data: dict) -> list[str]:
    lines = []
    platforms = _dict(data.get("platforms"))
    named = [
        label for key, label in (("windows", "Windows"), ("mac", "macOS"), ("linux", "Linux")) if platforms.get(key)
    ]
    if controller := _CONTROLLER.get(str(data.get("controller_support"))):
        named.append(controller)
    if named:
        lines.append("平台：" + "、".join(named))
    if genres := _descriptions(data.get("genres")):
        lines.append("类型：" + "、".join(genres))
    if categories := _descriptions(data.get("categories")):
        more = f"，只列出前 {_MAX_CATEGORIES} 项" if len(categories) > _MAX_CATEGORIES else ""
        lines.append(f"功能（{len(categories)} 项{more}）：" + "、".join(categories[:_MAX_CATEGORIES]))
    if languages := _languages(data.get("supported_languages")):
        lines.append(languages)
    if (score := _count(_dict(data.get("metacritic")).get("score"))) is not None:
        lines.append(f"媒体评分：Metacritic {score}")
    if rating := _rating(data):
        lines.append(rating)
    descriptors = _dict(data.get("content_descriptors"))
    ids = descriptors.get("ids")
    ids = ids if isinstance(ids, list) else []
    notes = [_CONTENT_DESCRIPTORS[i] for i in ids if isinstance(i, int) and i in _CONTENT_DESCRIPTORS]
    if note := _clean(descriptors.get("notes"))[:_MAX_NOTE_CHARS]:
        notes.append(note)
    if notes:
        lines.append("内容说明：" + "；".join(notes))
    fullgame = _dict(data.get("fullgame"))
    base_id = str(fullgame.get("appid") or "")
    if re.fullmatch(r"\d{1,18}", base_id):
        base = _clean(fullgame.get("name")) or base_id
        lines.append(f"本体游戏：{base}（{_STORE}/app/{int(base_id)}/）")
    dlc = data.get("dlc")
    if isinstance(dlc, list) and dlc:
        lines.append(f"DLC：{len(dlc)} 个")
    demos = data.get("demos")
    demos = demos if isinstance(demos, list) else []
    demo_ids = [i for d in demos if isinstance(d, dict) and isinstance(i := d.get("appid"), int) and 0 < i < _MAX_COUNT]
    if demo_ids:
        lines.append(f"试玩版：{_STORE}/app/{demo_ids[0]}/")
    return lines


def _release(data: dict) -> list[str]:
    release = _dict(data.get("release_date"))
    date = _clean(release.get("date"))
    if release.get("coming_soon") is True:
        return [f"尚未发行（预计 {date}）" if date and date != "即将推出" else "尚未发行"]
    return [f"发行于 {date}"] if date else []


def _price(data: dict, item: dict | None, region: str) -> list[str]:
    """The price, its discount and the discount's end, with the region when that is not China."""
    where = f"{region}，国区不出售" if region else "国区"
    if data.get("is_free") is True:
        return ["免费" + (f"（{where}）" if region else "")]
    price = _dict(data.get("price_overview"))
    final = _clean(price.get("final_formatted"))
    if not final:
        coming = _dict(data.get("release_date")).get("coming_soon") is True
        return [("尚未开售" if coming else "暂无售价") + (f"（{where}）" if region else "")]
    discount = price.get("discount_percent")
    initial = _clean(price.get("initial_formatted"))
    if not (isinstance(discount, int) and 0 < discount < 100 and initial):
        return [f"价格 {final}（{where}）"]
    facts = [f"价格 {final}（{where}，-{discount}%，原价 {initial}）"]
    if end := _discount_end(item):
        facts.append(f"折扣截止 {end}")
    return facts


def _discount_end(item: dict | None) -> str:
    option = _dict(_dict(item).get("best_purchase_option"))
    discounts = option.get("active_discounts")
    discounts = discounts if isinstance(discounts, list) else []
    ends = [
        stamp
        for d in discounts
        if isinstance(d, dict) and isinstance(stamp := d.get("discount_end_date"), int) and 0 < stamp < 10**11
    ]
    return cn_time(datetime.fromtimestamp(min(ends), UTC)) if ends else ""


def _reviews(item: dict | None, data: dict) -> list[str]:
    """The review summary over all languages (off-topic review bombs excluded, as the store shows it); just the
    review count from appdetails when the browse API failed."""
    reviews = _dict(_dict(item).get("reviews"))
    filtered = _dict(reviews.get("summary_filtered"))
    if summary := _review_summary(filtered):
        facts = [f"用户评测 {summary}"]
        unfiltered = _dict(reviews.get("summary_unfiltered"))
        if unfiltered.get("review_score") != filtered.get("review_score") and (full := _review_summary(unfiltered)):
            facts.append(f"计入话题外评测则为 {full}")
        return facts
    if (total := _count(_dict(data.get("recommendations")).get("total"))) is not None:
        return [f"用户评测 共 {cn_count(total)} 篇"]
    return ["暂无用户评测"] if item is not None else []


def _review_summary(summary: object) -> str:
    summary = _dict(summary)
    count = _count(summary.get("review_count"))
    if not count:
        return ""
    positive = _count(summary.get("percent_positive"))
    share = f"，{positive}% 好评" if positive is not None and positive <= 100 else ""
    # Score 0 means too few reviews for a verdict; its label then only repeats the count.
    score = summary.get("review_score")
    label = _clean(summary.get("review_score_label")) if isinstance(score, int) and 1 <= score <= 9 else ""
    return f"{label}（共 {cn_count(count)} 篇{share}）" if label else f"共 {cn_count(count)} 篇{share}"


def _about(html: str) -> str:
    text = fragment_text(_MEDIA_TAG_RE.sub("", html))
    # Markdown hard line breaks (two trailing spaces) only add noise for a model.
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _languages(raw: object) -> str:
    """The supported languages, stripped of HTML, and whether Simplified Chinese is one of them."""
    if not isinstance(raw, str) or not raw:
        return ""
    listed = _LINE_BREAK_RE.split(raw, maxsplit=1)[0]
    names = [n for part in _plain(listed).split(",") if (n := " ".join(part.split()))]
    if not names:
        return ""
    chinese = any(n.rstrip("*").strip() in ("简体中文", "Simplified Chinese") for n in names)
    notes = [f"{len(names)} 种", "含简体中文" if chinese else "不含简体中文"]
    if any(n.endswith("*") for n in names):
        notes.append("带 * 的有完整语音")
    if len(names) > _MAX_LANGUAGES:
        notes.append(f"只列出前 {_MAX_LANGUAGES} 种")
    return f"支持语言（{'，'.join(notes)}）：" + "、".join(names[:_MAX_LANGUAGES])


def _rating(data: dict) -> str:
    parts = []
    age = data.get("required_age")
    age = int(age) if isinstance(age, str) and age.isdecimal() and len(age) <= 3 else age
    if isinstance(age, int) and not isinstance(age, bool) and 0 < age < 100:
        parts.append(f"Steam 要求年满 {age} 岁")
    ratings = _dict(data.get("ratings"))
    for key, label in _RATING_BOARDS:
        rating = _clean(_dict(ratings.get(key)).get("rating"))[:20]
        if rating:
            parts.append(f"{label} {rating.upper()}" + ("+" if key == "cadpa" and rating.isdecimal() else ""))
    return "年龄分级：" + " · ".join(parts) if parts else ""


def _requirements(raw: object) -> str:
    minimum = _dict(raw).get("minimum")
    if not isinstance(minimum, str):
        return ""
    lines = [line for line in _plain(minimum).splitlines() if line and not line.startswith(("最低配置", "Minimum"))]
    text = "\n".join(f"- {line}" for line in lines)
    return text if len(text) <= _MAX_REQUIREMENTS_CHARS else text[:_MAX_REQUIREMENTS_CHARS] + "……"


def _plain(html: str) -> str:
    """Short HTML (requirements, language lists) as plain lines."""
    text = unescape(_TAG_RE.sub("", _LINE_BREAK_RE.sub("\n", html)))
    return "\n".join(" ".join(line.split()) for line in text.splitlines())


def _descriptions(raw: object) -> list[str]:
    items = raw if isinstance(raw, list) else []
    # Untranslated categories come as message keys (``#category_...``).
    found = (d for i in items if isinstance(i, dict) and (d := _clean(i.get("description"))) and not d.startswith("#"))
    return list(dict.fromkeys(found))


def _names(raw: object) -> str:
    names = [n for i in raw if (n := _clean(i))] if isinstance(raw, list) else []
    more = f" 等 {len(names)} 家" if len(names) > _MAX_NAMES else ""
    return "、".join(names[:_MAX_NAMES]) + more


def _clean(value: object) -> str:
    return " ".join(unescape(value).split()) if isinstance(value, str) else ""


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < _MAX_COUNT else None
