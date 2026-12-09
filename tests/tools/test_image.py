"""generate_image: the image route's OpenRouter-style /images call, and the picture becoming an ``img#N`` handle the
reply sends (moderated when it is made). Then ``send_image``, the message a picture goes out in."""

import base64
import io
import json
import os
from collections.abc import Callable
from typing import Any

import httpx
import nonebot
import pytest
from PIL import Image
from pydantic_ai import RunContext

from tests.support.agent import run_ctx
from tests.support.files import color_of, colors, png
from tests.support.qq import FakeQQ
from tests.support.routes import Routes
from yggdrasil import runtime
from yggdrasil.agent import media
from yggdrasil.agent.deps import Deps, Handle
from yggdrasil.agent.schema import BotReply, Section
from yggdrasil.agent.tools import images
from yggdrasil.delivery import send
from yggdrasil.ingest.writer import IncomingMessage
from yggdrasil.llm import registry
from yggdrasil.moderation.image import ImageVerdict
from yggdrasil.qq.model import Message, QQError, Sender, Unconfirmed
from yggdrasil.settings import Settings

pytestmark = pytest.mark.usefixtures("kept_pictures")

GROUP, TRIGGER, SENT = 10001, 555, 77
MODEL = "openai/gpt-image-test"
IMAGES = "https://openrouter.example.com/api/v1/images"


def _ok(picture: bytes, cost: float = 0.04) -> httpx.Response:
    item = {"b64_json": base64.b64encode(picture).decode(), "media_type": "image/png"}
    return httpx.Response(
        200, json={"data": [item], "usage": {"prompt_tokens": 12, "completion_tokens": 4175, "cost": cost}}
    )


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch, snapshot: Callable[..., runtime.Snapshot]) -> Routes:
    """The image route's provider; ``answers[IMAGES]`` is what it draws."""
    provider = runtime.ProviderInfo(1, "or", "https://openrouter.example.com/api/v1", "sk-test", {}, True, ())
    snapshot(
        providers={1: provider}, routes={"image": runtime.Route("image", 1, MODEL, {"quality": "high"}, None, None, {})}
    )
    routes = Routes({IMAGES: _ok(png())})
    routes.install(monkeypatch)
    return routes


def _body(upstream: Routes) -> dict[str, Any]:
    return json.loads(upstream.seen[-1].content)


def _qq(*, timeout: bool = False, fetched: bool = True) -> FakeQQ:
    """QQ confirms the picture as message ``SENT`` (or never does) and, unless ``fetched`` is off, hands it back as
    it may hand our own pictures back: with a ref but an empty url."""
    stored = {"type": "image", "data": {"ref": "res-abc", "url": "", "summary": "[图片]", "sticker": False, "sha1": ""}}
    return FakeQQ(
        {
            "send": Unconfirmed("no answer within 120s") if timeout else SENT,
            "message": (
                (lambda message_id, **_: Message(message_id, GROUP, Sender(10000, ""), 0, [stored]))
                if fetched
                else QQError("message not found")
            ),
        }
    )


def _sent(qq: FakeQQ) -> list[list[dict[str, Any]]]:
    return [call["segments"] for call in qq.called("send")]


def _ctx(qq: FakeQQ | None = None, *, moderated: bool = False) -> RunContext[Deps]:
    settings = Settings.model_validate({"moderation": {"enabled": moderated, "check_output": moderated}})
    return run_ctx(
        qq=qq,
        group_id=GROUP,
        user_id=20001,
        settings=settings,
        tool_call_id="call_1",
        trigger_message_id=TRIGGER,
        self_id=10000,
    )


def _naming(*keys: str) -> BotReply:
    return BotReply(mode="plain", sections=[Section(content="", images=list(keys))])


async def test_a_drawn_picture_is_a_handle_the_reply_sends(upstream: Routes):
    qq = _qq()
    ctx = _ctx(qq)
    result = await images.generate_image(ctx, "一只戴墨镜的猫", aspect_ratio="16:9", caption="墨镜猫")

    assert upstream.seen[0].url.path == "/api/v1/images"
    assert upstream.seen[0].headers["authorization"] == "Bearer sk-test"
    # The route's params go along; "auto" would leave aspect_ratio out.
    assert _body(upstream) == {
        "quality": "high",
        "model": MODEL,
        "prompt": "一只戴墨镜的猫",
        "n": 1,
        "aspect_ratio": "16:9",
    }
    assert "img#1" in str(result)
    assert "$0.040" in str(result)
    # Drawing sends nothing and is no action a run could end on with mode=done: the reply has to name the picture.
    assert _sent(qq) == []
    assert ctx.deps.actions == []
    assert colors(await images.reply_images(ctx.deps, _naming("img#1"))) == {"img#1": ("red", "墨镜猫")}


async def test_a_drawn_picture_can_be_drawn_over(upstream: Routes):
    ctx = _ctx()
    await images.generate_image(ctx, "一只猫")
    upstream.answers[IMAGES] = _ok(png("blue"))
    result = await images.generate_image(ctx, "改成蓝色", references=["img#1"])
    assert "img#2" in str(result)
    reference = _body(upstream)["input_references"][0]["image_url"]["url"]
    assert color_of(base64.b64decode(reference.split(",", 1)[1])) == "red"
    # Only the one the reply names goes out.
    assert colors(await images.reply_images(ctx.deps, _naming("img#2"))) == {"img#2": ("blue", "")}


async def test_a_large_picture_is_kept_as_a_smaller_webp_of_the_same_size(upstream: Routes):
    noisy = io.BytesIO()
    Image.frombytes("RGB", (512, 512), os.urandom(512 * 512 * 3)).save(noisy, "PNG")  # over the 600 KB send limit
    upstream.answers[IMAGES] = _ok(noisy.getvalue())
    ctx = _ctx()
    await images.generate_image(ctx, "x")
    [(sent, _caption)] = (await images.reply_images(ctx.deps, _naming("img#1"))).values()
    assert media.media_type(sent) == "image/webp"
    assert len(sent) <= 600 * 1024
    assert Image.open(io.BytesIO(sent)).size == (512, 512)


async def test_reference_images_go_as_data_urls(upstream: Routes):
    blue = png("blue")
    async with upstream.client() as client:
        await registry.generate_images("改成蓝色", references=[(blue, "image/png")], client=client)
    url = _body(upstream)["input_references"][0]["image_url"]["url"]
    assert url == "data:image/png;base64," + base64.b64encode(blue).decode()
    assert "aspect_ratio" not in _body(upstream)


async def test_a_refusal_reaches_the_model_and_leaves_no_picture(upstream: Routes):
    upstream.answers[IMAGES] = httpx.Response(400, json={"error": {"message": "Request rejected by the safety system"}})
    ctx = _ctx()
    result = await images.generate_image(ctx, "x")
    assert "画图失败：400 Request rejected by the safety system" in str(result)
    assert ctx.deps.handles.items == {}


async def test_a_run_draws_only_so_many_pictures(upstream: Routes):
    ctx = _ctx()
    upstream.answers[IMAGES] = httpx.Response(400, json={"error": {"message": "busy"}})
    await images.generate_image(ctx, "x")  # nothing drawn: does not count
    for i in range(images.MAX_DRAWN):
        upstream.answers[IMAGES] = _ok(png(size=(8 + i, 8)))
        assert f"img#{i + 1}" in str(await images.generate_image(ctx, "x"))
    asked = len(upstream.seen)
    result = await images.generate_image(ctx, "x")
    assert f"已经画了 {images.MAX_DRAWN} 张" in str(result)
    assert len(upstream.seen) == asked  # refused before anything was paid for


async def test_a_drawn_picture_is_moderated_once_when_it_is_made(upstream: Routes, monkeypatch: pytest.MonkeyPatch):
    checked: list[bytes] = []

    async def safe(blob: bytes) -> ImageVerdict:
        checked.append(blob)
        return ImageVerdict(True, "", "vision-model", 10, 2)

    monkeypatch.setattr(images, "check_image", safe)
    ctx = _ctx(moderated=True)
    await images.generate_image(ctx, "x")
    assert len(await images.reply_images(ctx.deps, _naming("img#1"))) == 1
    assert len(checked) == 1


async def test_an_unsafe_picture_is_no_handle(upstream: Routes, monkeypatch: pytest.MonkeyPatch):
    async def unsafe(_blob: bytes) -> ImageVerdict:
        return ImageVerdict(False, "gore", "vision-model", 10, 2)

    monkeypatch.setattr(images, "check_image", unsafe)
    ctx = _ctx(moderated=True)
    result = await images.generate_image(ctx, "x")
    assert "审核没通过（gore）" in str(result)
    assert ctx.deps.handles.items == {}


async def _send(qq: FakeQQ, picture: bytes, text: str = "") -> int | None:
    return await send.send_image(
        qq, group_id=GROUP, user_id=20001, reply_to=TRIGGER, images=[picture], text=text, self_id=10000, nickname=""
    )


async def test_a_picture_is_sent_replying_to_the_trigger_and_kept(recorded: list[IncomingMessage]):
    qq = _qq()
    assert await _send(qq, png(), "画好了") == SENT

    [message] = _sent(qq)
    assert message[0] == {"type": "reply", "data": {"message_id": TRIGGER}}
    assert message[1] == {"type": "text", "data": {"text": "画好了"}}
    assert message[2]["type"] == "image"
    assert base64.b64decode(message[2]["data"]["uri"].removeprefix("base64://")) == png()
    # Our own record keeps the picture, so a later "改一下这张图" can load it again although QQ gave no url for it.
    [own] = recorded
    assert own.is_self
    assert own.qq_message_id == SENT
    [segment] = own.segments
    assert (segment["type"], segment["data"]["ref"]) == ("image", "res-abc")
    again = await media.media_bytes(qq, GROUP, 20001, Handle("img#1", "image", segment["data"]), 1 << 20)
    assert again == (png(), "file")


async def test_a_picture_qq_wont_hand_back_is_still_kept(recorded: list[IncomingMessage]):
    qq = _qq(fetched=False)
    await _send(qq, png())
    [own] = recorded
    reply, segment = own.segments
    assert reply == {"type": "reply", "data": {"message_id": TRIGGER}}
    assert (segment["type"], segment["data"]["ref"], segment["data"]["url"]) == ("image", "", "")
    again = await media.media_bytes(qq, GROUP, 20001, Handle("img#1", "image", segment["data"]), 1 << 20)
    assert again == (png(), "file")


async def test_an_unconfirmed_picture_is_not_reported_as_failed(recorded: list[IncomingMessage]):
    # QQ can take longer than the call's timeout to confirm a picture it did post (the first prod drawing): the
    # caller learns it most likely went out and must not post it again.
    qq = _qq(timeout=True)
    assert await _send(qq, png()) is None
    [call] = qq.called("send")
    assert call["reply_timeout"] > nonebot.get_driver().config.api_timeout
    assert recorded == []  # no message id to record it under
