"""Sticker vectors: each tagged sticker's tags in the active embed space, and the stickers nearest to a stretch of chat
(``stickers.drop`` takes its candidates from them).

The vectors live in ``memory_vectors`` as kind ``sticker`` under group 0 (a sticker belongs to no group). The
``tag_stickers`` job writes them after tagging, not the memory pipelines; a new embed space starts without them and
is filled by the job's next runs.

Prod replay (main group, 50 logged decisions, 2026-12-04; picks judged blind from the stickers' tags): the decision
model picking among the 50 nearest of 1626 stickers gave the better pick in 18 cases and the worse one in 6 against
its pick from the weighted random 50 (21 even). Its own pick was the nearest sticker in 3 of 50, so the nearest one
alone is no substitute for the model.
"""

import asyncio
from collections.abc import Sequence

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import bindparam, select, text

from yggdrasil.core.log import LOGGER
from yggdrasil.db.base import EMBED_DIM
from yggdrasil.db.models import MemoryVector, Sticker
from yggdrasil.db.session import get_session
from yggdrasil.llm import registry
from yggdrasil.memory import vectors
from yggdrasil.runtime import snapshot

KIND = "sticker"
_BATCH = 64
_QUERY_TIMEOUT_S = 30
_INSTRUCTION = "给定群聊里最近的几条消息，找出最适合用来接话的表情包"

# The CTE is materialized so the order is exact: through the HNSW index a filtered query can come back short.
_NEAREST = text("""
WITH c AS MATERIALIZED (
  SELECT ref_id, embedding FROM memory_vectors WHERE kind = 'sticker' AND space_id = :s AND ref_id = ANY(:ids)
)
SELECT ref_id FROM c ORDER BY embedding <=> CAST(:qv AS halfvec) LIMIT :k
""").bindparams(bindparam("qv", type_=HALFVEC(EMBED_DIM)))


def sticker_text(description: str, usage: str, emotions: Sequence[str], ocr_text: str) -> str:
    parts = [description, f"适合：{usage}"]
    if emotions:
        parts.append(f"情绪：{'、'.join(emotions)}")
    if ocr_text:
        parts.append(f"图中文字：{ocr_text}")
    return "；".join(parts)


async def embed_pending() -> dict[str, int]:
    """Embed every tagged sticker that has no vector in the active space yet."""
    space = await vectors.resolve_space()
    if space is None:
        return {}
    has_vector = (
        select(MemoryVector.ref_id)
        .where(MemoryVector.kind == KIND, MemoryVector.space_id == space.id, MemoryVector.ref_id == Sticker.id)
        .exists()
    )
    missing = (
        select(Sticker.id, Sticker.description, Sticker.usage, Sticker.emotions, Sticker.ocr_text)
        .where(Sticker.kind == "image", Sticker.status == "ready", ~has_vector)
        .order_by(Sticker.id)
        .limit(_BATCH)
    )
    embedded = 0
    while True:
        async with get_session() as session:
            rows = (await session.execute(missing)).all()
        items = [(r.id, 0, sticker_text(r.description, r.usage, r.emotions, r.ocr_text)) for r in rows]
        embedded += await vectors.store_vectors(space, KIND, items)
        if len(rows) < _BATCH:
            return {"embedded": embedded}


async def nearest(sticker_ids: Sequence[int], chat: str, k: int) -> list[int] | None:
    """The ``k`` of ``sticker_ids`` whose tags are closest to ``chat``, nearest first. None when that cannot be told:
    no embed space, the embedding call failed, or too few of the stickers have a vector yet."""
    space = snapshot().embed_space
    if space is None or space.dim != EMBED_DIM:
        return None
    try:
        async with asyncio.timeout(_QUERY_TIMEOUT_S):
            [vec] = await registry.embed(
                [vectors.query_text(space.model, chat, _INSTRUCTION)], provider_id=space.provider_id, model=space.model
            )
    except Exception as e:
        LOGGER.warning("sticker retrieval: embedding the chat failed: {!r}", e)
        return None
    async with get_session() as session:
        params = {"s": space.id, "ids": list(sticker_ids), "qv": vec, "k": k}
        ids = list(await session.scalars(_NEAREST, params))
    return ids if len(ids) == min(k, len(sticker_ids)) else None
