"""Skills: tool bundles the chat model loads on demand.

A skill is a pydantic-ai capability with ``defer_loading``: until the model calls the framework's ``load_capability``
with its id, the instructions carry only its one-line description (the framework's catalog) and none of its tools or
instructions. Which skills a run may load is ``tools.skills`` (global and per group), and only group chat runs (job
reports included) get any. A reply that continues an answer rebuilds the skills that answer had
(``pipeline.session``), so what it loaded stays usable.

One more bundle is loaded the same way and needs no entry in ``tools.skills``, because ``tools.enabled`` already turns
its tools on: ``draw``, the ``render_*`` / ``generate_image`` tools of a chat run. And one goes by who asks, not by the
group: ``ops``, the management tools, owned by ``yggdrasil.ops.skill`` and injected via ``extra`` by the caller.

A run that cannot load anything has its skills at hand from the start instead (``at_hand``): a chat request that
goes on from a tldr answer, whose earlier requests offered no ``load_capability``. ``ops`` is never at hand.
"""

from collections.abc import Callable, Mapping
from typing import NamedTuple

from pydantic_ai import Tool
from pydantic_ai.capabilities import AbstractCapability

from yggdrasil.agent.deps import Deps
from yggdrasil.agent.skills import draw, memory, qq
from yggdrasil.settings import Settings

OPS_SKILL_ID = "ops"


class Skill(NamedTuple):
    capability: Callable[[], AbstractCapability[Deps]]
    tools: Callable[[], list[Tool[Deps]]]
    instructions: str


SKILLS: dict[str, Skill] = {
    qq.ID: Skill(qq.capability, qq.tools, qq.INSTRUCTIONS),
    memory.ID: Skill(memory.capability, memory.tools, memory.INSTRUCTIONS),
}


def skill_names(settings: Settings, handler: str, group_id: int | None, *, superuser: bool = False) -> list[str]:
    """The skills this run may load: the ones in ``tools.skills`` the catalog knows, in group chat runs only; and
    ``ops`` when a ``superuser`` asks, in a group or in private."""
    if handler != "chat":
        return []
    names = [] if group_id is None else [name for name in dict.fromkeys(settings.tools.skills) if name in SKILLS]
    return [*names, OPS_SKILL_ID] if superuser else names


def skills_for(
    names: list[str],
    drawing: list[str] | None = None,
    *,
    extra: Mapping[str, Callable[[], AbstractCapability[Deps]]] | None = None,
) -> list[AbstractCapability[Deps]]:
    """The named skills, built for one run; ``drawing`` (``draw.skill_tools``) adds the draw skill with those tools.
    Higher-layer skills such as ``ops`` are passed in ``extra`` so ``agent.skills`` stays acyclic."""
    factories = extra or {}
    built = [factories[name]() if name in factories else SKILLS[name].capability() for name in names]
    return [*built, draw.capability(drawing)] if drawing else built


def at_hand(names: list[str]) -> tuple[list[Tool[Deps]], list[str]]:
    """The named skills for a run that has them from the start: their tools, and what each tells the model about
    them, for the caller to say."""
    return [tool for name in names for tool in SKILLS[name].tools()], [SKILLS[name].instructions for name in names]
