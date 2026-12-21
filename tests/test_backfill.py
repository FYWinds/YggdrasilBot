"""Importing a group's history (``yggdrasil.backfill``): what is stored already is told apart page by page. And a
message the bot knows only from the quote in a reply to it."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from tests.support.db import insert_message, purge_groups
from tests.support.groups import fresh_group
from tests.support.plugin import load_plugin
from tests.support.qq import FakeQQ, incoming
from yggdrasil import backfill
from yggdrasil.db.models import Message as StoredMessage
from yggdrasil.db.session import get_session
from yggdrasil.ingest.writer import WRITER
from yggdrasil.qq import segments as seg
from yggdrasil.qq.model import Message, Sender
from yggdrasil.runtime import GroupInfo

GROUP, SELF, MEMBER = fresh_group(), 10001, 20001


@pytest.fixture
async def group() -> AsyncIterator[int]:
    await purge_groups(GROUP)
    yield GROUP
    await purge_groups(GROUP)


def _said(message_id: int, at: datetime, text: str) -> Message:
    return Message(message_id, GROUP, Sender(MEMBER, "阿明"), int(at.timestamp()), [seg.text(text)])


def _history(*pages: list[Message]) -> FakeQQ:
    """A connection whose group history is ``pages``, newest first; nothing after them."""
    left = list(pages)

    def history(**_: Any) -> list[Message]:
        return left.pop(0) if left else []

    return FakeQQ({"history": history}, self_id=SELF)


@pytest.mark.db
async def test_only_what_is_missing_is_imported(group: int, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    minute = timedelta(minutes=1)
    await insert_message(group, "早就存了", user_id=MEMBER, sent_at=now - 3 * minute, qq_message_id=101)
    # A protocol's message ids repeat over time: this one is an older message that happens to carry id 105.
    await insert_message(group, "很久以前", user_id=MEMBER, sent_at=now - 40 * minute, qq_message_id=105)
    qq = _history(
        [
            _said(105, now - minute, "新的，和旧消息撞了号"),
            _said(103, now - 2 * minute, "新的"),
            _said(101, now - 3 * minute, "早就存了"),
        ]
    )
    monkeypatch.setattr(backfill.qq_client, "connected", lambda: qq)
    monkeypatch.setattr(backfill, "_PAUSE_S", 0)

    assert await backfill.backfill(group) == 2

    async with get_session() as s:
        rows = await s.scalars(select(StoredMessage.plain_text).where(StoredMessage.group_id == group))
        assert sorted(rows) == sorted(["早就存了", "很久以前", "新的，和旧消息撞了号", "新的"])


@pytest.mark.db
async def test_a_message_known_only_from_a_quote_is_stored_once(group: int) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    minute = timedelta(minutes=1)
    await insert_message(group, "收到过的", user_id=MEMBER, sent_at=now - 2 * minute, qq_message_id=201)

    assert not await backfill.keep_quoted(group, _said(201, now - 2 * minute, "收到过的"), SELF)
    assert await backfill.keep_quoted(group, _said(202, now - minute, "没收到的"), SELF)
    assert not await backfill.keep_quoted(group, _said(202, now - minute, "没收到的"), SELF)  # the next reply to it
    # Someone quoting an old message says nothing about a gap in what the bot has.
    assert not await backfill.keep_quoted(group, _said(150, now - timedelta(days=30), "很久以前的"), SELF)

    await WRITER.flush()
    async with get_session() as s:
        rows = await s.scalars(select(StoredMessage.plain_text).where(StoredMessage.group_id == group))
        assert sorted(rows) == sorted(["收到过的", "没收到的"])


@pytest.mark.db
async def test_a_reply_brings_the_message_it_quotes_into_the_history_ahead_of_itself(
    group: int, snapshot: Callable[..., Any]
) -> None:
    # Prod, 2026-12-22: QQ's endpoint never delivered a message with a link; "review this" in reply to it found
    # nothing to review, though the reply itself carried the link.
    plugin = load_plugin()
    snapshot(groups={group: GroupInfo(group, "g", True, {})})
    now = datetime.now(UTC).replace(microsecond=0)
    quoted = _said(301, now - timedelta(minutes=1), "https://example.com/pull/38")
    said = incoming(
        [seg.reply(301), seg.text("看一下这个")],
        group_id=group,
        user_id=MEMBER,
        self_id=SELF,
        message_id=305,
        reply=quoted,
        time=int(now.timestamp()),
    )
    said.reply_from_quote = True

    await plugin.dispatch(FakeQQ({}, self_id=SELF), said)

    await WRITER.flush()
    async with get_session() as s:
        rows = await s.execute(
            select(StoredMessage.qq_message_id, StoredMessage.plain_text, StoredMessage.reply_to_qq_id)
            .where(StoredMessage.group_id == group)
            .order_by(StoredMessage.id)
        )
        assert [tuple(r) for r in rows] == [(301, "https://example.com/pull/38", None), (305, "看一下这个", 301)]


async def test_a_backfill_that_dies_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nobody awaits the task: unreported, the gap it was to fill would go unnoticed.
    async def dies(_group_id: int, *, before: datetime | None = None) -> int:
        raise RuntimeError(f"statement timeout before {before}")

    monkeypatch.setattr(backfill, "backfill", dies)
    errors: list[str] = []
    sink = backfill.LOGGER.add(lambda line: errors.append(line.record["message"]), level="ERROR")
    try:
        assert backfill.request_backfill(GROUP)
        await asyncio.sleep(0.01)
    finally:
        backfill.LOGGER.remove(sink)

    assert errors == [f"backfill-{GROUP} failed"]
