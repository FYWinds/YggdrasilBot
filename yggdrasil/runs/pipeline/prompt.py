"""What the agent of a chat or tldr run is told: its instructions."""

from datetime import datetime

from yggdrasil.core.config import APP_CONFIG
from yggdrasil.core.prompts import render
from yggdrasil.core.runtime import snapshot
from yggdrasil.core.settings import Settings, ToolSettings
from yggdrasil.domain.chat.people import self_label
from yggdrasil.runs.pipeline.session import SWITCH_MARK
from yggdrasil.sandbox.grants import bridge_url


def _bridged(cfg: ToolSettings) -> bool:
    """Workspace code can call the bot's tools (agent.bridge): the bridge is served and the limit allows calls."""
    return cfg.bridge_run_limit > 0 and bridge_url() is not None


def instructions(
    handler: str,
    settings: Settings,
    group_id: int | None,
    *,
    tools: list[str],
    sandbox: ToolSettings | None,
    draw: bool,
    report: bool,
    nonce: str,
) -> str:
    """The ``<handler>_system`` prompt. ``tools`` names what the run offers up front; ``sandbox`` is the settings of
    the workspace suite when the run has it, and ``draw`` says that it can load the draw skill. Without a
    ``group_id`` the run is in a superuser's private chat. Nothing about the request goes here (see
    ``pipeline.session``)."""
    group_name = ""
    if group_id is not None:
        info = snapshot().groups.get(group_id)
        group_name = info.name if info else ""
    return render(
        f"{handler}_system",
        persona=settings.persona,
        group_name=group_name or "本群",
        private=group_id is None,
        now=now_text(),
        tools=tools,
        sandbox=sandbox is not None,
        sandbox_bridge=sandbox is not None and _bridged(sandbox),
        feedback=settings.tools.feedback,
        report=report,
        style=render("style_rules", draw=draw),
        data_rules=render("data_rules", nonce=nonce, me=self_label(settings.persona.name), sandbox=sandbox is not None),
    )


def workspace_rules(cfg: ToolSettings, tools: list[str]) -> str:
    """How to work in the workspace, for a run with the ``tools`` (the suite's included). Few runs use the workspace
    and this is long, so it is not in the instructions: the first ``open_workspace`` of a conversation hands it over
    (``Deps.workspace_rules``)."""
    return render(
        "workspace_rules",
        tools=tools,
        sandbox=cfg,
        sandbox_links=bool(APP_CONFIG.sandbox_link_domain),
        sandbox_bridge=_bridged(cfg),
    )


def switch_note(
    settings: Settings,
    group_id: int | None,
    *,
    tools: list[str],
    sandbox: ToolSettings | None,
    skills: list[str],
    nonce: str,
) -> str:
    """What a chat request that goes on from a tldr answer is told, in a system message after the request
    (``pipeline.session``): the chat instructions for a run with ``tools``, and what the skills it has at hand say
    about theirs (``skills``, the texts). Nothing is loaded on demand in such a run, the draw tools included."""
    told = instructions("chat", settings, group_id, tools=tools, sandbox=sandbox, draw=False, report=False, nonce=nonce)
    return SWITCH_MARK + render("chat_switch", instructions=told, skills=skills)


def now_text() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %A")
