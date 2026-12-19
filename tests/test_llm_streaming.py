"""A streamed model request that says nothing, or does not end, is cut: before its first event the route's next
model takes over, later the request fails. On a simulated clock: the waits pass at once and in order."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import AgentInfo, FunctionModel

from yggdrasil.llm.errors import note_fallback
from yggdrasil.llm.streaming import FIRST_EVENT_S, IDLE_S, TOTAL_S, MeteredModel, drain_events

pytestmark = pytest.mark.looptime


def _never(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    raise AssertionError("requests stream")


def _model(name: str, *waits: float) -> MeteredModel:
    """A model that says one word after each of ``waits`` seconds."""

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for i, wait in enumerate(waits):
            await asyncio.sleep(wait)
            yield f"{name}{i} "

    return MeteredModel(
        FunctionModel(_never, stream_function=stream, model_name=name), task="chat", label=name, display=name
    )


async def _ask(model: MeteredModel | FallbackModel) -> str:
    result = await Agent(model).run("在吗", event_stream_handler=drain_events)
    return result.output


async def test_a_model_that_does_not_start_in_time_hands_over_to_the_next_one() -> None:
    silent, ready = _model("silent", FIRST_EVENT_S + 1), _model("ready", 1)
    assert await _ask(FallbackModel(silent, ready, fallback_on=note_fallback)) == "ready0 "


async def test_a_stream_that_stops_midway_fails_the_request() -> None:
    with pytest.raises(ModelAPIError, match="中途停了"):
        await _ask(_model("stuck", 1, IDLE_S + 1))


async def test_a_slow_stream_that_keeps_talking_is_left_alone() -> None:
    # Longer than the two silence limits together; never silent for as long as one.
    waits = [FIRST_EVENT_S - 1, IDLE_S - 1, IDLE_S - 1]
    assert await _ask(_model("slow", *waits)) == "".join(f"slow{i} " for i in range(len(waits)))


async def test_an_answer_that_does_not_end_fails_the_request() -> None:
    # A word every ten seconds, for twice the limit: never silent, never done.
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(ModelAPIError, match="还没有写完"):
        await _ask(_model("endless", *[10.0] * int(TOTAL_S * 2 / 10)))
    assert loop.time() - started == pytest.approx(TOTAL_S, abs=1)


async def test_an_answer_that_ends_just_inside_the_limit_is_kept() -> None:
    waits = [10.0] * int(TOTAL_S / 10 - 1)
    assert await _ask(_model("long", *waits)) == "".join(f"long{i} " for i in range(len(waits)))
