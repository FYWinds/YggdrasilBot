"""The ``draw`` skill: a chat run offers its picture tools (``render_*``, ``generate_image``) on demand, and a model
that answers in text is told the reply's shape by us (``agent.schema.reply_format``)."""

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tests.support.agent import run_ctx
from tests.support.models import Respond
from tests.support.qq import FakeQQ
from tests.support.run import Script, resolved_model
from yggdrasil.agent.budget import ToolBudget
from yggdrasil.agent.deps import Deps
from yggdrasil.agent.skills import draw, skills_for
from yggdrasil.agent.tools import tools_for
from yggdrasil.execution.runner import RunExecutor
from yggdrasil.pipeline import plan
from yggdrasil.pipeline.reply import build_reply_agent
from yggdrasil.schema import PLAIN_MAX_CHARS, PLAIN_MAX_IMAGES, BotReply, Section, SourceRef, reply_format
from yggdrasil.settings import Settings

RENDER = ["render_mermaid", "render_markdown", "render_html"]
DONE = ToolCallPart("final_result", {"mode": "done"})


async def _run(script: Script, handler: str, enabled: list[str]) -> None:
    """A ``handler`` run in a group with these tools on."""
    settings = Settings.model_validate({"tools": {"enabled": enabled}})
    shape = plan.shape(handler, settings, 1, superuser=False, session=None, suite=lambda _: False, pins=lambda _: False)
    agent = Agent(
        FunctionModel(script),
        output_type=BotReply,
        deps_type=Deps,
        tools=tools_for(shape.upfront),
        capabilities=skills_for(shape.skills, shape.drawing),
    )
    await agent.run("问个问题", deps=run_ctx().deps)


async def test_chat_offers_the_picture_tools_only_after_the_model_loads_them() -> None:
    script = Script(ToolCallPart("load_capability", {"id": "draw"}), DONE)
    await _run(script, "chat", ["read_url", *RENDER, "generate_image"])

    assert script.tools[0].keys() == {"read_url", "load_capability"}
    assert draw.GENERATE_DESCRIPTION in script.instructions[0]  # the catalog line says what loading it is for
    assert script.tools[1].keys() >= {*RENDER, "generate_image"}
    [loaded] = script.returned(1)
    assert "render_markdown" in loaded["instructions"]
    assert "generate_image" in loaded["instructions"]


async def test_the_skill_says_nothing_about_a_tool_the_group_has_off() -> None:
    script = Script(ToolCallPart("load_capability", {"id": "draw"}), DONE)
    await _run(script, "chat", ["read_url", *RENDER])

    assert draw.GENERATE_DESCRIPTION not in script.instructions[0]
    assert "generate_image" not in script.tools[1]
    assert "generate_image" not in script.returned(1)[0]["instructions"]


async def test_a_chat_run_without_picture_tools_and_a_tldr_run_have_no_skill() -> None:
    plain = Script(DONE)
    await _run(plain, "chat", ["read_url"])
    assert plain.tools[0].keys() == {"read_url"}

    tldr = Script(DONE)
    await _run(tldr, "tldr", ["read_url", *RENDER])
    assert tldr.tools[0].keys() == {"read_url", *RENDER}  # at hand, as before


def test_the_reply_shape_names_every_field_of_the_reply() -> None:
    shape = reply_format()
    for model in (BotReply, Section, SourceRef):
        for name in model.model_fields:
            assert f'"{name}"' in shape, name


def test_the_reply_shape_gives_the_limits_of_a_plain_answer() -> None:
    # A chat request that replies to a tldr answer runs on the tldr instructions, which say nothing about plain.
    mode = next(line for line in reply_format().splitlines() if line.startswith("- mode"))
    assert f"{PLAIN_MAX_CHARS} 字" in mode
    assert f"{PLAIN_MAX_IMAGES} 张图" in mode


def _in_text(respond: Respond) -> Agent[Deps, BotReply]:
    """The chat agent of a route whose model answers in text."""
    executor = RunExecutor(FakeQQ(), "chat", Settings(), 1, user_id=2, trigger_message_id=3)
    budget = ToolBudget(requests=5, tool_calls=5)
    model = resolved_model(FunctionModel(respond), prompted=True)
    return build_reply_agent(executor, model, budget=budget, tools=[], capabilities=[], instructions="规则")


async def test_a_model_that_answers_in_text_is_told_the_shape_and_its_json_becomes_the_reply() -> None:
    told: list[str] = []

    def respond(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        told.append(info.instructions or "")
        return ModelResponse(parts=[TextPart('{"mode": "plain", "sections": [{"content": "四"}]}')])

    result = await _in_text(respond).run("2+2", deps=run_ctx().deps)

    assert result.output == BotReply(mode="plain", sections=[Section(content="四")])
    assert told[0].startswith("规则")
    assert reply_format() in told[0]
    assert '"properties"' not in told[0]  # pydantic-ai's JSON schema is not sent as well


FOUR = '{"mode": "plain", "sections": [{"content": "四"}]}'


@pytest.mark.parametrize(
    ("turns", "requests"),
    [
        (["\ufffd" + FOUR], 1),  # a stray character before the JSON
        (["The question is simple.\n" + FOUR], 1),
        ([f"```json\n{FOUR}\n```"], 1),  # fenced: pydantic-ai's own business, must keep working
        (["这题不用 JSON 也能答：四。", FOUR], 2),  # no JSON object at all still goes back for a rewrite
    ],
)
async def test_what_a_model_writes_before_its_json_answer_is_dropped(turns: list[str], requests: int) -> None:
    left = list(turns)

    def respond(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(left.pop(0))])

    result = await _in_text(respond).run("2+2", deps=run_ctx().deps)

    assert result.output == BotReply(mode="plain", sections=[Section(content="四")])
    assert result.usage.requests == requests
