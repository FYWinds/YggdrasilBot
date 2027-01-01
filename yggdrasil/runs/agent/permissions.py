"""Who may make the bot act: decided in code from the message, never by the model."""

from collections.abc import Collection
from typing import Literal

from yggdrasil.qq.model import Incoming

Role = Literal["member", "admin", "owner", "superuser"]


def speaker_role(incoming: Incoming, superusers: Collection[int]) -> Role:
    if incoming.user_id in superusers:
        return "superuser"
    if incoming.group_id is not None and incoming.sender.role in ("owner", "admin"):
        return incoming.sender.role
    return "member"
