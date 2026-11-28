"""Stack Overflow and the Stack Exchange sites: a question with its answers and comments from the Stack Exchange API."""

import asyncio
import html
import re
from datetime import UTC, datetime
from typing import TypeIs

import httpx

from yggdrasil.tools.errors import ToolError
from yggdrasil.tools.web.adapters.common import cn_count, cn_time, fragment_text, optional_json
from yggdrasil.tools.web.model import API_USER_AGENT, AdapterResult, Extracted

# Exact hosts outside stackexchange.com; every host ending in HOST_SUFFIX is a Stack Exchange site too.
HOSTS = (
    "stackoverflow.com",
    "www.stackoverflow.com",
    "meta.stackoverflow.com",
    "ja.stackoverflow.com",
    "es.stackoverflow.com",
    "pt.stackoverflow.com",
    "ru.stackoverflow.com",
    "ja.meta.stackoverflow.com",
    "es.meta.stackoverflow.com",
    "pt.meta.stackoverflow.com",
    "ru.meta.stackoverflow.com",
    "superuser.com",
    "www.superuser.com",
    "meta.superuser.com",
    "serverfault.com",
    "www.serverfault.com",
    "meta.serverfault.com",
    "askubuntu.com",
    "www.askubuntu.com",
    "meta.askubuntu.com",
    "mathoverflow.net",
    "www.mathoverflow.net",
    "meta.mathoverflow.net",
    "stackapps.com",
    "www.stackapps.com",
)
HOST_SUFFIX = ".stackexchange.com"

_SE_API = "https://api.stackexchange.com/2.3"
# An API filter (filter ids never expire) that embeds every answer and every comment in the question: a read is one
# request (two for an /a/ link) of the 300 a day the API allows an IP without a key. It includes .items,
# .error_id, .error_name, .error_message; question.title, link, tags, score, view_count, answer_count,
# accepted_answer_id, creation_date, last_activity_date, closed_date, closed_reason, closed_details, locked_date,
# owner, body, comment_count, comments, answers; answer.answer_id, question_id, score, is_accepted, creation_date,
# owner, body, comment_count, comments; comment.score, owner, body; shallow_user.display_name;
# closed_details.original_questions; original_question.question_id, title. Rebuild it with
# GET /2.3/filters/create?base=none&unsafe=false&include=<those fields, ";"-separated, as "question.title">.
_SE_FILTER = "!*bYnZ.(UHct6Echxfe*bDGLWwcy*DON2HQfpcWxjHEmXRjJNpePLz2MYnc1ZB0Z3m"
_SE_QUESTION_RE = re.compile(r"/questions/(\d{1,18})(?:/[^/]+(?:/(\d{1,18}))?)?/?")
_SE_SHORT_RE = re.compile(r"/([qa])/(\d{1,18})(?:/\d+)?/?")
_SE_MAX_ANSWERS = 15
_SE_MAX_QUESTION_COMMENTS = 10
_SE_MAX_ANSWER_COMMENTS = 5


def site_param(host: str) -> str:
    """The API's ``site`` parameter for a Stack Exchange host: ``space`` for space.stackexchange.com, ``space.meta``
    for its meta (also under the older name meta.space.stackexchange.com), ``meta.stackoverflow`` and
    ``ja.meta.stackoverflow`` for those metas, ``mathoverflow.net`` as it is."""
    host = host.lower().removeprefix("www.")
    if host.endswith(HOST_SUFFIX):
        name = host.removesuffix(HOST_SUFFIX)
        return f"{name.removeprefix('meta.')}.meta" if name.startswith("meta.") else name
    return host if host.endswith(".net") else host.removesuffix(".com")  # MathOverflow's keep the domain


async def question(client: httpx.AsyncClient, url: httpx.URL) -> AdapterResult:
    """A question with its answers (the linked one first, then by votes) and their comments: the pages answer
    plain clients with a bot check, and the browser gets mostly site navigation."""
    answer_id: int | None = None
    if match := _SE_QUESTION_RE.fullmatch(url.path):
        question_id = int(match.group(1))
        answer_id = int(match.group(2)) if match.group(2) else None
    elif (match := _SE_SHORT_RE.fullmatch(url.path)) and match.group(1) == "q":
        question_id = int(match.group(2))
    elif match:
        answer_id = int(match.group(2))
        found = await _se_items(client, f"/answers/{answer_id}", url.host)
        if found is None:
            return None
        if not found:
            raise ToolError(f"{url.host} 上没有这个回答，或已被删除")
        owner = found[0].get("question_id") if isinstance(found[0], dict) else None
        if not _se_int(owner):
            return None
        question_id = owner
    else:
        return None
    items = await _se_items(client, f"/questions/{question_id}", url.host)
    if items is None:
        return None
    if not items:
        raise ToolError(f"{url.host} 上没有这个问题，或已被删除")
    data = items[0]
    if not isinstance(data, dict) or not isinstance(data.get("title"), str):
        return None
    link = data.get("link")
    if not isinstance(link, str) or not link.startswith("https://"):
        link = f"https://{url.host}/questions/{question_id}"
    text = await asyncio.to_thread(format_stack_exchange, data, answer_id, f"https://{url.host}")
    return Extracted(link, html.unescape(data["title"]), text, "stackexchange")


async def _se_items(client: httpx.AsyncClient, path: str, host: str) -> list | None:
    """The ``items`` of an API call; ``None`` when the call fails or answers an error object (throttled, unknown
    site)."""
    data = await optional_json(
        client.get(
            f"{_SE_API}{path}",
            params={"site": site_param(host), "filter": _SE_FILTER},
            headers={"User-Agent": API_USER_AGENT},
        ),
        "stack exchange api",
    )
    if not isinstance(data, dict) or data.get("error_id") is not None or not isinstance(data.get("items"), list):
        return None
    return data["items"]


def format_stack_exchange(question: dict, linked: int | None, site: str) -> str:
    """Title, facts, tags and closing, the question with its comments, then the answers: ``linked`` (an answer id)
    first, then by votes; ``site`` (``https://host``) builds the links of duplicate targets."""
    facts = [f"{question['score']} 分"] if _se_int(question.get("score")) else []
    if _se_int(views := question.get("view_count")):
        facts.append(f"浏览 {cn_count(views)} 次")
    answers = [a for a in _se_list(question.get("answers")) if isinstance(a, dict)]
    count = raw if _se_int(raw := question.get("answer_count")) else len(answers)
    facts += [f"{count} 个回答", f"提问者 {_se_name(question)}"]
    if asked := _se_time(question.get("creation_date")):
        facts.append(f"提问于 {asked}")
    if active := _se_time(question.get("last_activity_date")):
        facts.append(f"最后活动 {active}")
    lines = [html.unescape(str(question.get("title") or "")), " · ".join(facts)]
    if tags := [html.unescape(t) for t in _se_list(question.get("tags")) if isinstance(t, str)]:
        lines.append("标签：" + "、".join(tags))
    lines += _se_closed(question, site)
    if question.get("locked_date"):
        lines.append("（问题已锁定，不能再投票、评论或回答）")
    lines += ["", "问题：", fragment_text(str(question.get("body") or "")) or "（无正文）"]
    lines += _se_comments(question, _SE_MAX_QUESTION_COMMENTS, "问题下的评论")
    if not answers:
        return "\n".join([*lines, "", "还没有回答。"])
    accepted = question.get("accepted_answer_id")
    ranked = sorted(answers, key=lambda a: -_se_score(a))  # stable: ties stay in posting order
    shown = ranked[:_SE_MAX_ANSWERS] + [
        a for a in ranked[_SE_MAX_ANSWERS:] if a.get("answer_id") in (linked, accepted) or a.get("is_accepted") is True
    ]
    shown.sort(key=lambda a: linked is None or a.get("answer_id") != linked)
    scope = "全部显示" if len(shown) == len(answers) else f"按得分显示其中 {len(shown)} 个"
    lines += ["", f"回答（共 {count} 个，{scope}）："]
    if linked is not None and not any(a.get("answer_id") == linked for a in shown):
        lines.append("（链接指向的回答已不存在）")
    number = 0
    for answer in shown:
        if answer.get("answer_id") == linked:
            label = "链接指向的回答"
        else:
            number += 1
            label = f"回答 {number}"
        if answer.get("is_accepted") is True or (accepted is not None and answer.get("answer_id") == accepted):
            label += " · 已采纳"
        head = [f"{answer['score']} 分"] if _se_int(answer.get("score")) else []
        head.append(_se_name(answer))
        if answered := _se_time(answer.get("creation_date")):
            head.append(answered)
        lines += ["", f"【{label}】" + " · ".join(head), fragment_text(str(answer.get("body") or ""))]
        lines += _se_comments(answer, _SE_MAX_ANSWER_COMMENTS, "评论")
    return "\n".join(lines)


def _se_closed(question: dict, site: str) -> list[str]:
    if not question.get("closed_date") and not question.get("closed_reason"):
        return []
    line = "（问题已关闭"
    if reason := question.get("closed_reason"):
        line += f"：{html.unescape(str(reason))}"
    if closed := _se_time(question.get("closed_date")):
        line += f"，关闭于 {closed}"
    details = raw if isinstance(raw := question.get("closed_details"), dict) else {}
    originals = [
        o for o in _se_list(details.get("original_questions")) if isinstance(o, dict) and _se_int(o.get("question_id"))
    ]
    if not originals:
        return [line + "）"]
    targets = [f"- {html.unescape(str(o.get('title') or ''))}：{site}/questions/{o['question_id']}" for o in originals]
    return [line + "；与下面的问题重复）", *targets]


def _se_comments(post: dict, cap: int, label: str) -> list[str]:
    """The ``cap`` highest-voted comments of a post in their posting order, one line each."""
    comments = [c for c in _se_list(post.get("comments")) if isinstance(c, dict) and c.get("body")]
    if not comments:
        return []
    total = raw if _se_int(raw := post.get("comment_count")) else len(comments)
    if len(comments) > cap:
        top = sorted(range(len(comments)), key=lambda i: -_se_score(comments[i]))[:cap]
        comments = [comments[i] for i in sorted(top)]
    scope = f"{total} 条" if len(comments) == total else f"共 {total} 条，显示得分最高的 {len(comments)} 条"
    lines = ["", f"{label}（{scope}）："]
    for comment in comments:
        votes = f"（{score} 赞）" if (score := _se_score(comment)) > 0 else ""
        lines.append(f"- {_se_name(comment)}{votes}：{' '.join(fragment_text(str(comment['body'])).split())}")
    return lines


def _se_name(post: dict) -> str:
    owner = raw if isinstance(raw := post.get("owner"), dict) else {}
    name = owner.get("display_name")
    return html.unescape(name) if isinstance(name, str) and name.strip() else "匿名用户"


def _se_time(stamp: object) -> str | None:
    if not _se_int(stamp):
        return None
    try:
        return cn_time(datetime.fromtimestamp(stamp, UTC))
    except (OverflowError, OSError, ValueError):
        return None


def _se_score(post: dict) -> int:
    return score if _se_int(score := post.get("score")) else 0


def _se_list(value: object) -> list:
    return value if isinstance(value, list) else []


def _se_int(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) < 10**12
