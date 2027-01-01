"""Agent tools; failures are returned as text so the model can adapt.

Everything in ``ALL_TOOLS`` is read-only, and workspace code may call it too (``agent.bridge``). Action tools
(``action_tools``) change things; chat and tldr runs have them. ``recall_message`` (``agent/tools/recall.py``) takes
back only the bot's own messages in the group; ``record_feedback`` (``agent/tools/feedback.py``) only writes down what
the model heard. The sandbox workspace suite lives in ``agent/tools/sandbox.py`` (its job tools in
``agent/tools/jobs.py``). This module never imports them, and the suite's gate ``suite_enabled`` sits here, next to
the handler policy it reads, so they need nothing from it.
"""

from collections.abc import Awaitable, Callable

from pydantic_ai import Tool

from yggdrasil.core.settings import Settings
from yggdrasil.runs.agent.deps import Deps
from yggdrasil.runs.agent.tools import attachments, feedback, history, images, recall, web
from yggdrasil.runs.agent.tools.base import ToolResult

ALL_TOOLS: dict[str, Callable[..., Awaitable[ToolResult]]] = {
    "web_search": web.web_search,
    "read_url": web.read_url,
    "read_x": web.read_x,
    "search_x": web.search_x,
    "search_history": history.search_history,
    "get_messages_around": history.get_messages_around,
    "recent_chat": history.recent_chat,
    "search_images": history.search_images,
    "lookup_glossary": history.lookup_glossary,
    "get_profile": history.get_profile,
    "expand_forward": attachments.expand_forward,
    "read_file": attachments.read_file,
    "view_image": attachments.view_image,
    "render_mermaid": images.render_mermaid,
    "render_markdown": images.render_markdown,
    "render_html": images.render_html,
    "generate_image": images.generate_image,
}


# chat gets recent chat injected into the prompt; tldr summarizes the target itself, so it fetches chat
# context only on demand and gets no profiles (they slant the summary toward the asker). The sandbox
# suite (pseudo tool name SANDBOX, see agent/tools/sandbox.py) is chat only.
SANDBOX = "sandbox"
_HANDLER_EXCLUDED: dict[str, frozenset[str]] = {
    "chat": frozenset({"recent_chat"}),
    "tldr": frozenset({"get_profile", "generate_image", SANDBOX}),
}


def _sandbox_requested(enabled: list[str], handler: str) -> bool:
    """Whether this handler's settings ask for the sandbox suite (deployment gates are checked separately)."""
    return SANDBOX in enabled and SANDBOX not in _HANDLER_EXCLUDED.get(handler, frozenset())


def suite_enabled(
    settings: Settings, handler: str, group_id: int | None, *, global_settings: Settings, configured: bool
) -> bool:
    """Whether this run gets the sandbox suite: group chat runs only, when the group's ``tools.enabled``
    names ``sandbox``, the global kill switch is on and the deployment has a sandbox configured."""
    return (
        group_id is not None
        and _sandbox_requested(settings.tools.enabled, handler)
        and global_settings.tools.sandbox_enabled
        and configured
    )


def tool_names(enabled: list[str], handler: str) -> list[str]:
    excluded = _HANDLER_EXCLUDED.get(handler, frozenset())
    return [name for name in enabled if name in ALL_TOOLS and name not in excluded]


def tools_for(names: list[str]) -> list[Tool[Deps]]:
    return [Tool(ALL_TOOLS[name], takes_ctx=True) for name in names]


def action_tools(settings: Settings) -> list[Tool[Deps]]:
    """The action tools: ``record_feedback`` where ``tools.feedback`` is on. Settings alone decide them, so a reply
    that continues an answer sends the tools that answer had (``pipeline.session``) unless they changed in between."""
    tools = [Tool(recall.recall_message, takes_ctx=True)]
    if settings.tools.feedback:
        tools.append(Tool(feedback.record_feedback, takes_ctx=True))
    return tools
