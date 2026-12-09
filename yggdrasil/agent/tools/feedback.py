"""``record_feedback``: the model writes down what a member said about the bot itself, for whoever maintains it.

An action tool (``agent.tools.action_tools``): every run has it and the model decides when a remark is feedback. A
row in ``feedback`` (the console's 反馈 page) and a private message to the superusers."""

from typing import Literal
from uuid import UUID

from pydantic_ai import RunContext

from yggdrasil.agent.deps import Deps
from yggdrasil.agent.tools.base import chat_tool
from yggdrasil.db.models import Feedback
from yggdrasil.db.session import get_session
from yggdrasil.moderation.review import notify_admins
from yggdrasil.tools.errors import ToolError

type Kind = Literal["bug", "answer", "wish", "praise", "other"]
KIND_LABELS: dict[str, str] = {"bug": "故障", "answer": "回答", "wish": "建议", "praise": "表扬", "other": "其他"}
MAX_PER_RUN = 2  # one request rarely holds more than one opinion; a model in a loop must not flood the page
SUMMARY_MAX_CHARS, QUOTE_MAX_CHARS = 300, 500
_ACTION = "feedback"


@chat_tool("record_feedback")
async def record_feedback(ctx: RunContext[Deps], kind: Kind, summary: str, quote: str = "") -> str:
    """把群友对你自己（这个 bot）的反馈记下来，给维护者看。群友说你答错了、答得不好、哪里出故障或不好用、希望你有
    什么功能，或者夸你时调用；只记对你本身的意见，不记普通聊天、对别人或别的东西的评价，也不记只是换个说法再问一遍。
    kind：bug 出故障、功能坏了；answer 回答有误、没答到点上或表达方式不好；wish 想要的功能或改进；praise 表扬；
    other 其他。summary 用一两句话写清他的意见和针对的是什么，让没看过聊天的人也能看懂；quote 是他的原话。
    记下来不影响这次回复：该纠正的照常纠正，该回答的照常回答；他只是提意见、没有别的要回时，回一句短话或选
    mode=done。"""
    deps = ctx.deps
    summary, quote = summary.strip(), quote.strip()
    if not summary:
        raise ToolError("summary 不能为空：写清他的意见是什么")
    if sum(action.startswith(_ACTION) for action in deps.actions) >= MAX_PER_RUN:
        raise ToolError(f"这次请求已经记了 {MAX_PER_RUN} 条反馈，不用再记")
    row = Feedback(
        group_id=deps.group_id,
        user_id=deps.user_id,
        invocation_id=UUID(deps.invocation_id) if deps.invocation_id else None,
        about_qq_message_id=deps.answer_message_id,
        kind=kind,
        summary=summary[:SUMMARY_MAX_CHARS],
        quote=quote[:QUOTE_MAX_CHARS],
    )
    async with get_session() as session:
        session.add(row)
        await session.flush()
        number = row.id
    deps.actions.append(f"{_ACTION} F{number}")
    where = f"群 {deps.group_id}" if deps.group_id is not None else "私聊"
    said = f"\n原话：{row.quote}" if row.quote else ""
    await notify_admins(
        deps.qq, f"收到反馈 F{number}（{KIND_LABELS[kind]}）\n{where}，QQ {deps.user_id}\n{row.summary}{said}"
    )
    return f"已记录（F{number}），维护者会看到。"
