"""A group's stored chat as one file, for workspace code to count and chart (``media("chat")``, ``agent.bridge``).

Postgres writes the CSV itself (``COPY``) and it is compressed as it arrives. 200,000 messages take 0.7 s and 9 MB that
way (prod, 2026-12-23), so nothing is cached: a cache would have to follow new, recalled and opted-out messages."""

import zlib

from yggdrasil.db.session import get_session
from yggdrasil.ingest.writer import WRITER

NAME = "chat.csv.gz"
_GZIP = 31  # zlib's wbits for a gzip container

# ``words``: the text without placeholders (``[图片]``), mentions and links, cut the way the BM25 index cuts it. These
# jieba tokens overlap (第二 / 二行 / 第二行): fine for a word cloud, not for an exact count.
_QUERY = r"""
SELECT m.id, m.qq_message_id AS qq_id, m.reply_to_qq_id AS reply_to,
       to_char(m.sent_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS') AS time,
       m.user_id, m.sender_name AS name, m.is_self::int AS is_bot, m.plain_text AS text,
       array_to_string(
           regexp_replace(m.plain_text, '\[[^][\n]{0,60}\]|@\S+|https?://\S+', ' ', 'g')::pdb.jieba::text[], ' '
       ) AS words
FROM messages m
WHERE m.group_id = $1 AND NOT m.recalled AND NOT EXISTS (
    SELECT 1 FROM user_profiles p WHERE p.group_id = m.group_id AND p.user_id = m.user_id AND p.opted_out
)
ORDER BY m.sent_at, m.id
"""


async def export(group_id: int) -> bytes:
    """Every stored message of the group as gzipped CSV, oldest first, without recalled ones and those of members who
    asked not to be recorded."""
    await WRITER.settle()
    gz = zlib.compressobj(1, wbits=_GZIP)
    out = bytearray()

    async def write(data: bytes) -> None:
        out.extend(gz.compress(data))

    async with get_session() as session:
        connection = (await (await session.connection()).get_raw_connection()).driver_connection
        assert connection is not None
        await connection.copy_from_query(_QUERY, group_id, output=write, format="csv", header=True)
    out.extend(gz.flush())
    return bytes(out)
