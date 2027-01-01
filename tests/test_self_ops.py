import pytest

from yggdrasil.core.errors import ToolError
from yggdrasil.runs.ops.tools import merge_patch, qq_gate


def test_qq_gate_reads_freely_writes_by_allowlist_and_never_leaks_or_leaves() -> None:
    allowed = ["set_group_ban", "set_group_leave", "set_group_member_mute", "quit_group"]
    assert qq_gate("onebot", "get_group_list", allowed) is False
    assert qq_gate("onebot", "_get_group_notice", allowed) is False
    assert qq_gate("onebot", "set_group_ban", allowed) is True
    for action in ("get_cookies", "get_csrf_token", "nc_get_rkey", "set_group_kick", "set_group_leave"):
        with pytest.raises(ToolError):
            qq_gate("onebot", action, allowed)
    # Each protocol's own names: Milky's never-list holds even when the allow-list names it.
    assert qq_gate("milky", "get_group_member_list", allowed) is False
    assert qq_gate("milky", "set_group_member_mute", allowed) is True
    for action in ("quit_group", "accept_group_invitation", "get_cookies", "kick_group_member"):
        with pytest.raises(ToolError):
            qq_gate("milky", action, allowed)


def test_merge_patch_merges_nested_and_null_removes_back_to_inherited() -> None:
    doc = {"moderation": {"default_rule": {"threshold": 0.5}, "enabled": True}, "persona": {"name": "x"}}
    out = merge_patch(doc, {"moderation": {"default_rule": {"threshold": None}, "check_input": False}, "persona": None})
    # Emptied sections disappear entirely so the inherited value applies again.
    assert out == {"moderation": {"enabled": True, "check_input": False}}
    assert doc["persona"] == {"name": "x"}  # input untouched
