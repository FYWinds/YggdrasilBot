"""Memory console: fact scores and archive state, restoring an archived fact (which curation then keeps); ending
and archiving topics that are still open."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import delete, select

from tests.memory.helpers import mv
from tests.support.groups import fresh_group
from yggdrasil.db.models import Topic, UserProfile, UserProfileFact
from yggdrasil.db.session import get_session
from yggdrasil.memory import topics
from yggdrasil.memory.curation import cap_facts
from yggdrasil.memory.search import open_topics
from yggdrasil.settings import MemorySettings

pytestmark = pytest.mark.db

GROUP, USER = fresh_group(), 20003
TOPIC_GROUP, OTHER_GROUP = fresh_group(), fresh_group()


async def _cleanup() -> None:
    async with get_session() as s:
        await s.execute(delete(UserProfileFact).where(UserProfileFact.group_id == GROUP))
        await s.execute(delete(UserProfile).where(UserProfile.group_id == GROUP))


@pytest.fixture
async def facts() -> AsyncIterator[dict[str, int]]:
    await _cleanup()
    now = datetime.now(UTC)
    rows = {
        "engineer": UserProfileFact(fact="是后端工程师", importance=5, weight=5.0, scored_at=now),
        "arch": UserProfileFact(
            fact="用 Arch Linux", importance=3, weight=3.0, scored_at=now, archived_at=now, archive_reason="cap"
        ),
    }
    async with get_session() as s:
        s.add(UserProfile(group_id=GROUP, user_id=USER, display_name="老王"))
        for f in rows.values():
            f.group_id, f.user_id, f.source_msg_ids = GROUP, USER, [1]
        s.add_all(rows.values())
        await s.flush()
        ids = {k: f.id for k, f in rows.items()}
    yield ids
    await _cleanup()


async def test_restored_fact_comes_back_locked_and_curation_keeps_it(
    client: httpx.AsyncClient, facts: dict[str, int]
) -> None:
    base = f"/api/memory/profiles/{GROUP}/{USER}"
    shown = (await client.get(base)).json()["facts"]
    # Active facts first; scores and archive state are shown.
    assert [(f["fact"], f["importance"], f["weight"], f["archive_reason"], f["locked"]) for f in shown] == [
        ("是后端工程师", 5, 5.0, None, False),
        ("用 Arch Linux", 3, 3.0, "cap", False),
    ]

    r = await client.post(f"{base}/facts/{facts['arch']}/restore")
    assert r.status_code == 200
    assert (r.json()["archived_at"], r.json()["archive_reason"], r.json()["locked"]) == (None, None, True)
    assert (await client.post(f"{base}/facts/{facts['engineer']}/restore")).status_code == 409
    assert (await client.post(f"/api/memory/profiles/{GROUP}/1/facts/{facts['arch']}/restore")).status_code == 404

    # A cap of one active fact would archive it again, but a restored fact is kept.
    async with get_session() as s:
        assert await cap_facts(s, GROUP, MemorySettings(facts_per_user=1)) == 0
    shown = (await client.get(base)).json()["facts"]
    assert [(f["fact"], f["archived_at"]) for f in shown] == [("是后端工程师", None), ("用 Arch Linux", None)]


@pytest.fixture
async def open_ids() -> AsyncIterator[dict[str, int]]:
    """Three open topics in one group, one in another."""

    async def cleanup() -> None:
        async with get_session() as s:
            await s.execute(delete(Topic).where(Topic.group_id.in_([TOPIC_GROUP, OTHER_GROUP])))

    await cleanup()
    now = datetime.now(UTC)
    rows = {
        name: Topic(
            group_id=OTHER_GROUP if name == "elsewhere" else TOPIC_GROUP,
            title=name,
            summary="摘要",
            participants=[USER] if name == "a" else [],
            start_at=now,
            end_at=now,
            first_msg_id=1,
            last_msg_id=1,
            msg_count=1,
            status="open",
        )
        for name in ("a", "b", "c", "elsewhere")
    }
    async with get_session() as s:
        s.add_all(rows.values())
        await s.flush()
        ids = {name: t.id for name, t in rows.items()}
    yield ids
    await cleanup()


async def _topic(topic_id: int) -> Topic:
    async with get_session() as s:
        topic = await s.get(Topic, topic_id)
        assert topic is not None
        return topic


async def test_an_open_topic_can_be_ended_or_archived_by_hand(
    client: httpx.AsyncClient, open_ids: dict[str, int]
) -> None:
    mine = await client.get("/api/memory/topics", params={"group_id": TOPIC_GROUP, "user_id": USER})
    assert [t["title"] for t in mine.json()["items"]] == ["a"]  # the filter by participant
    r = await client.post(f"/api/memory/topics/{open_ids['a']}/close")
    assert (r.status_code, r.json()["status"]) == (200, "closed")
    assert (await client.post(f"/api/memory/topics/{open_ids['a']}/close")).status_code == 409  # already ended
    r = await client.post(f"/api/memory/topics/{open_ids['b']}/archive", json={"archived": True})
    assert (r.status_code, r.json()["status"]) == (200, "archived")
    assert [t.title for t in await open_topics(TOPIC_GROUP)] == ["c"]  # what requests still list as ongoing
    for name in ("a", "b"):
        assert (await _topic(open_ids[name])).closed_at is not None  # profiles read topics in the order they ended

    # Segmenting that began before the topic was ended adds its messages and does not open the topic again.
    late = mv(0, "还在聊")
    async with get_session() as s:
        op = topics.ContinueTopic(topic_id=open_ids["a"], message_ids=[late.id])
        await topics._apply(s, TOPIC_GROUP, [op], {late.id: late})  # pyright: ignore[reportPrivateUsage]
    continued = await _topic(open_ids["a"])
    assert (continued.status, continued.msg_count) == ("closed", 1)


@pytest.mark.usefixtures("open_ids")
async def test_ending_all_open_topics_leaves_other_groups_alone(client: httpx.AsyncClient) -> None:
    r = await client.post("/api/memory/topics/close-open", json={"group_id": TOPIC_GROUP})
    assert r.json() == {"closed": 3}
    assert await open_topics(TOPIC_GROUP) == []
    assert [t.title for t in await open_topics(OTHER_GROUP)] == ["elsewhere"]
    async with get_session() as s:
        ended = (await s.scalars(select(Topic.closed_at).where(Topic.group_id == TOPIC_GROUP))).all()
    assert all(ended)
