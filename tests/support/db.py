"""Rows for database tests (marked ``db``; see tests/fixtures.py, which empties the tables before each)."""

import math
from datetime import UTC, datetime
from typing import Any

from yggdrasil.core.db.base import EMBED_DIM
from yggdrasil.core.db.models import EmbedSpace, Message, Provider, Topic
from yggdrasil.core.db.partitions import confirm_months, ensure_month
from yggdrasil.core.db.session import get_session
from yggdrasil.core.runtime import EmbedSpaceInfo
from yggdrasil.qq.segments import text as text_seg


async def insert_message(
    group_id: int,
    text: str = "",
    *,
    user_id: int = 20001,
    sender_name: str = "群友",
    sent_at: datetime | None = None,
    qq_message_id: int = 1,
    segments: list[dict[str, Any]] | None = None,
    reply_to_qq_id: int | None = None,
    recalled: bool = False,
    is_self: bool = False,
) -> int:
    """Store a chat message (by default a text message sent now); its row id."""
    sent_at = sent_at or datetime.now(UTC)
    async with get_session() as s:
        # A new database has partitions for the last months only: a test's fixed date falls out of them in time.
        month = await ensure_month(await s.connection(), sent_at)
        m = Message(
            sent_at=sent_at,
            group_id=group_id,
            user_id=user_id,
            qq_message_id=qq_message_id,
            reply_to_qq_id=reply_to_qq_id,
            sender_name=sender_name,
            plain_text=text,
            segments=segments if segments is not None else [text_seg(text)] if text else [],
            recalled=recalled,
            recalled_at=datetime.now(UTC) if recalled else None,
            is_self=is_self,
        )
        s.add(m)
        await s.flush()
        message_id = m.id
    confirm_months([month])
    return message_id


def topic(group_id: int, title: str, **columns: Any) -> Topic:
    """An open topic of one message sent now, not stored yet; ``columns`` sets anything else."""
    now = datetime.now(UTC)
    base = {"summary": f"{title}的摘要", "start_at": now, "end_at": now}
    base |= {"first_msg_id": 1, "last_msg_id": 1, "msg_count": 1}
    return Topic(group_id=group_id, title=title, **(base | columns))


def unit_vector(cos: float) -> list[float]:
    """A unit vector at cosine ``cos`` to the first axis."""
    vec = [0.0] * EMBED_DIM
    vec[0], vec[1] = cos, math.sqrt(1 - cos * cos)
    return vec


async def embed_space() -> EmbedSpaceInfo:
    """Store an embedding space and its provider."""
    async with get_session() as s:
        provider = Provider(name="test-embed", base_url="http://embed.example.com/v1")
        s.add(provider)
        await s.flush()
        es = EmbedSpace(provider_id=provider.id, model="test-embed", dim=EMBED_DIM)
        s.add(es)
        await s.flush()
        return EmbedSpaceInfo(es.id, provider.id, es.model)
