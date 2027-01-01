"""recall_message: takes back the bot's own messages, and says so only when QQ confirms it."""

from typing import Any

import pytest

from tests.support.agent import run_ctx
from tests.support.db import insert_message
from tests.support.groups import fresh_group
from tests.support.qq import FakeQQ
from yggdrasil.qq.model import QQError
from yggdrasil.runs.agent.tools import recall
from yggdrasil.runs.execution import recalls

GROUP, MEMBER = fresh_group(), 20001


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recall, "_NOTICE_WAIT_S", 0.2)


def _qq(*, ignored: int = 0, refused: int = 0) -> FakeQQ:
    """QQ sends its recall notice for every message but ``ignored`` (too old, yet reported as done) and ``refused``."""

    def answer(*, group_id: int, message_id: int, **_: Any) -> Any:
        if message_id == refused:
            return QQError("no such message")
        if message_id != ignored:
            recalls.recall(group_id, message_id)
        return None

    return FakeQQ({"recall": answer})


async def _bot_message(qq_id: int) -> int:
    return await insert_message(GROUP, "卡片", qq_message_id=qq_id, is_self=True)


@pytest.mark.db
async def test_a_member_has_several_bot_messages_recalled_without_replying_to_them() -> None:
    first, second = await _bot_message(7001), await _bot_message(7002)
    qq = _qq()
    ctx = run_ctx(qq=qq, group_id=GROUP, user_id=MEMBER)

    assert await recall.recall_message(ctx, [first, second, first]) == f"已撤回 #{first}、#{second}"
    assert [c["message_id"] for c in qq.called("recall")] == [7001, 7002]
    assert ctx.deps.actions == ["recall 7001", "recall 7002"]


@pytest.mark.db
async def test_what_was_not_recalled_is_named_with_the_reason() -> None:
    gone, old, refused = [await _bot_message(i) for i in (7101, 7102, 7103)]
    theirs = await insert_message(GROUP, "我说的", user_id=MEMBER, qq_message_id=7104)
    qq = _qq(ignored=7102, refused=7103)
    ctx = run_ctx(qq=qq, group_id=GROUP, user_id=MEMBER)

    said = str(await recall.recall_message(ctx, [gone, old, refused, theirs, 999_999_999]))

    assert said.startswith(f"已撤回 #{gone}。没撤成：")
    for part in (
        f"#{old}：QQ 没有撤掉它",
        f"#{refused}：no such message",
        f"#{theirs}：不是你发的",
        "#999999999：没有",
    ):
        assert part in said
    assert 7104 not in [c["message_id"] for c in qq.called("recall")]
    assert ctx.deps.actions == ["recall 7101"]


async def test_without_ids_it_is_the_message_replied_to() -> None:
    qq = _qq()
    assert "已撤回" in str(await recall.recall_message(run_ctx(qq=qq, group_id=GROUP, answer_message_id=7201)))
    assert [c["message_id"] for c in qq.called("recall")] == [7201]

    assert "message_ids" in str(await recall.recall_message(run_ctx(qq=qq, group_id=GROUP)))  # replies to nothing
    assert len(qq.called("recall")) == 1
