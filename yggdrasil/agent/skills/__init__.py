"""Skills: tool bundles the chat model loads on demand.

A skill is a pydantic-ai capability with ``defer_loading``: until the model calls the framework's ``load_capability``
with its id, the instructions carry only its one-line description (the framework's catalog) and none of its tools or
instructions. Which skills a run may load is ``tools.skills`` (global and per group), and only group chat runs (job
reports included) get any. A reply that continues an answer rebuilds the skills that answer had
(``pipeline.session``), so what it loaded stays usable.

One more bundle is loaded the same way and needs no entry in ``tools.skills``, because ``tools.enabled`` already turns
its tools on: ``draw``, the ``render_*`` / ``generate_image`` tools of a chat run.
"""

from collections.abc import Callable

from pydantic_ai.capabilities import AbstractCapability

from yggdrasil.agent.deps import Deps
from yggdrasil.agent.skills import draw, memory, qq
from yggdrasil.settings import Settings

SKILLS: dict[str, Callable[[], AbstractCapability[Deps]]] = {qq.ID: qq.capability, memory.ID: memory.capability}


def skill_names(settings: Settings, handler: str, group_id: int | None) -> list[str]:
    """The skills this run may load: the ones in ``tools.skills`` the catalog knows, in group chat runs only."""
    if handler != "chat" or group_id is None:
        return []
    return [name for name in dict.fromkeys(settings.tools.skills) if name in SKILLS]


def skills_for(names: list[str], drawing: list[str] | None = None) -> list[AbstractCapability[Deps]]:
    """The named skills, built for one run; ``drawing`` (``draw.skill_tools``) adds the draw skill with those tools."""
    built = [SKILLS[name]() for name in names]
    return [*built, draw.capability(drawing)] if drawing else built
