"""The group's stored chat as a file for workspace code: ``media("chat")`` over the tool bridge."""

import csv
import gzip
import io
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.support.db import insert_message
from tests.support.qq import FakeQQ
from yggdrasil import relay
from yggdrasil.agent import bridge
from yggdrasil.memory.privacy import set_opt_out
from yggdrasil.qq import client as qq_client
from yggdrasil.relay.grants import ToolScope
from yggdrasil.relay.server import Relay
from yggdrasil.runtime import Snapshot

GROUP, OTHER = 10001, 10002


@pytest.fixture
async def client(
    snapshot: Callable[..., Snapshot], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    snapshot()
    bridge.register_bridge()
    monkeypatch.setattr(qq_client, "connected", FakeQQ)
    async with httpx.AsyncClient() as http:
        transport = httpx.ASGITransport(app=Relay(http).app())
        async with httpx.AsyncClient(transport=transport, base_url="http://relay.test") as c:
            yield c


async def _chat(client: httpx.AsyncClient, *tools: str) -> httpx.Response:
    token = await relay.issue_token(
        group_id=GROUP,
        job_id="job1",
        models=[],
        max_input_tokens=0,
        max_output_tokens=0,
        ttl_s=600,
        scope=ToolScope(tools, 20002, "inv-1", 30),
    )
    return await client.post("/v1/media", headers={"Authorization": f"Bearer {token}"}, json={"ref": "chat"})


async def test_a_run_that_cannot_search_the_chat_cannot_download_it(client: httpx.AsyncClient) -> None:
    refused = await _chat(client, "read_url")
    assert refused.status_code == 403
    assert "search_history" in refused.json()["error"]


@pytest.mark.db
async def test_the_file_holds_what_the_group_said_and_nothing_it_should_not(client: httpx.AsyncClient) -> None:
    at = datetime(2026, 12, 1, 16, 30, tzinfo=UTC)
    quirk = '草，"真的"\n第二行[图片] @乙 https://example.com/a'
    # Stored newest first: the file is in the order things were said.
    await insert_message(GROUP, "对", user_id=2, sent_at=at + timedelta(minutes=1), qq_message_id=12, reply_to_qq_id=11)
    first = await insert_message(GROUP, quirk, user_id=1, sender_name="甲", sent_at=at, qq_message_id=11)
    await insert_message(GROUP, "撤回的", user_id=1, sent_at=at, qq_message_id=13, recalled=True)
    await insert_message(GROUP, "别记我", user_id=3, sent_at=at, qq_message_id=14)
    await insert_message(OTHER, "别的群", user_id=1, sent_at=at, qq_message_id=15)
    await set_opt_out(GROUP, 3, True)

    got = await _chat(client, "search_history")

    assert got.status_code == 200
    assert got.headers["x-ygg-file-name"] == "chat.csv.gz"
    rows = list(csv.DictReader(io.StringIO(gzip.decompress(got.content).decode(), newline="")))
    assert [(r["text"], r["user_id"], r["reply_to"]) for r in rows] == [(quirk, "1", ""), ("对", "2", "11")]
    said = rows[0]
    assert (said["id"], said["qq_id"], said["name"], said["is_bot"]) == (str(first), "11", "甲", "0")
    assert said["time"] == "2026-12-02 00:30:00"  # Beijing time
    assert set(said["words"].split()) == {"草", "，", '"', "真的", "第二", "二行", "第二行"}
