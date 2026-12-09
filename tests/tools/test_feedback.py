"""record_feedback: what a member says about the bot becomes a row for its maintainers, and a private message to the
superusers (rows in the local database are removed afterwards)."""

import random
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.usage import UsageLimits
from sqlalchemy import delete, select

from tests.support.agent import run_ctx
from tests.support.groups import fresh_group
from tests.support.models import streaming_model
from tests.support.qq import FakeQQ, incoming
from yggdrasil import runtime
from yggdrasil.agent.tools import feedback
from yggdrasil.db.models import Feedback, Invocation
from yggdrasil.db.session import get_session
from yggdrasil.llm.registry import ResolvedModel
from yggdrasil.moderation.guard import Verdict
from yggdrasil.pipeline import invoke
from yggdrasil.qq.model import Login, Message, Sender
from yggdrasil.qq.segments import text as text_seg
from yggdrasil.settings import Settings
from yggdrasil.triggers.index import Resolved

pytestmark = pytest.mark.db

GROUP, BOT, ALICE, OWNER = fresh_group(), 10002, 20001, 30001


@pytest.fixture(autouse=True)
async def _rows(snapshot: Callable[..., runtime.Snapshot]) -> AsyncIterator[None]:
    snapshot(superusers=frozenset({OWNER}))
    yield
    async with get_session() as s:
        await s.execute(delete(Feedback).where(Feedback.group_id == GROUP))
        await s.execute(delete(Invocation).where(Invocation.group_id == GROUP))


async def _stored() -> list[Feedback]:
    async with get_session() as s:
        return list(await s.scalars(select(Feedback).where(Feedback.group_id == GROUP).order_by(Feedback.id)))


def _told(qq: FakeQQ) -> list[tuple[int, str]]:
    """The private messages sent: (to whom, the text)."""
    sent = [call for call in qq.called("send") if call["group_id"] is None]
    return [(call["user_id"], "".join(s["data"]["text"] for s in call["segments"])) for call in sent]


async def test_a_remark_is_stored_and_the_superusers_are_told() -> None:
    run = Invocation(group_id=GROUP, user_id=ALICE, handler="chat", status="running")
    async with get_session() as s:
        s.add(run)
    qq = FakeQQ()
    ctx = run_ctx(qq=qq, group_id=GROUP, user_id=ALICE, invocation_id=str(run.id), answer_message_id=4242)

    result = await feedback.record_feedback(ctx, "answer", " 上一条把两个版本的数据标反了 ", "你这图画反了吧" * 200)

    [row] = await _stored()
    assert f"F{row.id}" in str(result)
    assert (row.user_id, row.invocation_id, row.about_qq_message_id) == (ALICE, run.id, 4242)
    assert (row.kind, row.summary, row.status) == ("answer", "上一条把两个版本的数据标反了", "open")
    assert len(row.quote) == feedback.QUOTE_MAX_CHARS  # a pasted wall of text is cut, not refused
    [(to, text)] = _told(qq)
    assert to == OWNER
    assert f"F{row.id}" in text
    assert "上一条把两个版本的数据标反了" in text
    assert str(GROUP) in text
    assert ctx.deps.actions == [f"feedback F{row.id}"]  # a remark with nothing to answer may end with mode=done


async def test_a_run_records_only_a_few_and_none_without_a_summary() -> None:
    qq = FakeQQ()
    ctx = run_ctx(qq=qq, group_id=GROUP, user_id=ALICE)
    assert "summary 不能为空" in str(await feedback.record_feedback(ctx, "wish", "  "))
    for i in range(feedback.MAX_PER_RUN):
        assert "已记录" in str(await feedback.record_feedback(ctx, "wish", f"想要功能 {i}"))
    refused = await feedback.record_feedback(ctx, "wish", "又一个")
    assert "不用再记" in str(refused)
    assert [row.summary for row in await _stored()] == ["想要功能 0", "想要功能 1"]
    assert len(_told(qq)) == feedback.MAX_PER_RUN


async def test_a_remark_in_reply_to_an_answer_names_that_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the pipeline: the model hears a complaint in a reply to one of the bot's messages and records it."""
    answer = random.randint(1, 2**30)

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        assert "record_feedback" in {tool.name for tool in info.function_tools}  # every run has it
        if any(isinstance(part, ToolReturnPart) for message in messages for part in message.parts):
            reply = {"mode": "plain", "sections": [{"content": "记下了，抱歉"}]}
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])
        args = {"kind": "answer", "summary": "说上一条总结漏了重点", "quote": "你这总结漏了最重要的一条"}
        return ModelResponse(parts=[ToolCallPart("record_feedback", args)])

    def chat_model(task: str, **_: Any) -> ResolvedModel:
        return ResolvedModel(task, streaming_model(respond), {}, UsageLimits(), "test")

    async def moderate(stage: str, *_a: Any, **_k: Any) -> Verdict:
        return Verdict(stage, "Skipped", 0.0)

    async def react(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(invoke, "chat_model", chat_model)
    monkeypatch.setattr(invoke, "moderate", moderate)
    monkeypatch.setattr(invoke, "react", react)
    qq = FakeQQ({"login": Login(BOT, "Yggdrasil")}, self_id=BOT)
    quoted = Message(answer, GROUP, Sender(BOT, "Yggdrasil"), 1760000000, [text_seg("总结")])
    words = "你这总结漏了最重要的一条"
    m = incoming(words, group_id=GROUP, user_id=ALICE, self_id=BOT, message_id=answer + 1, to_me=True, reply=quoted)
    settings = Settings.model_validate({"moderation": {"enabled": False}})
    resolved = Resolved("chat", 2, "", (), "quoted_or_self", 0, False)
    inv = invoke.Invocator(qq, m, resolved, "chat", words, settings, GROUP)

    assert await inv.run() == "ok"

    [row] = await _stored()
    assert (row.about_qq_message_id, row.invocation_id, row.user_id) == (answer, inv.invocation_id, ALICE)
    assert [to for to, _ in _told(qq)] == [OWNER]
