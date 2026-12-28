"""What a request passes before its run starts: repeats, rate limits, a free slot."""

import contextlib
from collections.abc import Awaitable, Callable

from yggdrasil.core.kv import redis_client
from yggdrasil.core.log import LOGGER
from yggdrasil.core.metrics import INVOCATIONS
from yggdrasil.core.settings import Settings
from yggdrasil.domain.delivery.send import react
from yggdrasil.qq.client import QQ
from yggdrasil.qq.model import Incoming
from yggdrasil.runs.execution import ratelimit, recalls


async def admitted(
    qq: QQ,
    incoming: Incoming,
    handler: str,
    settings: Settings,
    start: Callable[[recalls.Watch], Awaitable[str]],
    *,
    superuser: bool,
    repeat: str | None,
) -> None:
    """``start`` a run (it returns the run's status) once the limits let it: not a repeat of one just answered
    (``repeat``: what makes two requests one), within the rate limits, in a free slot, not recalled meanwhile."""
    group_id, user_id, message_id = incoming.group_id, incoming.user_id, incoming.message_id
    if superuser:
        repeat = None
    if repeat is not None and not await _first(repeat, settings.ratelimit.repeat_window_s):
        LOGGER.info("repeated {} request ignored user={} group={}", handler, user_id, group_id)
        INVOCATIONS.add(1, {"handler": handler, "outcome": "repeat"})
        await react(qq, group_id, message_id, settings.interaction.silent_emoji)
        return
    answered = False
    try:
        if reason := await ratelimit.check(group_id, user_id, settings.ratelimit, superuser=superuser):
            LOGGER.info("rate limited ({}) user={} group={}", reason, user_id, group_id)
            INVOCATIONS.add(1, {"handler": handler, "outcome": "ratelimited"})
            await react(qq, group_id, message_id, settings.interaction.ratelimited_emoji)
            return
        with recalls.watch(group_id, message_id) as watch:
            async with ratelimit.slot(group_id, user_id, settings.ratelimit) as granted:
                if not granted:
                    LOGGER.info("request dropped: queue full or timed out user={} group={}", user_id, group_id)
                    INVOCATIONS.add(1, {"handler": handler, "outcome": "busy"})
                    await react(qq, group_id, message_id, settings.interaction.ratelimited_emoji)
                    return
                if watch.stopped:
                    LOGGER.info("{} request recalled while queued user={} group={}", handler, user_id, group_id)
                    INVOCATIONS.add(1, {"handler": handler, "outcome": "cancelled"})
                    return
                answered = await start(watch) not in ("failed", "cancelled")
    finally:
        if repeat is not None and not answered:
            # Nothing came of it (rate limited, queue full, failed, recalled): asking again must work.
            with contextlib.suppress(Exception):
                await _forget(repeat)


async def _first(key: str, seconds: int) -> bool:
    """True when nobody made this request in the last ``seconds`` (and records this one)."""
    if seconds <= 0:
        return True
    return bool(await redis_client().set(key, "1", ex=seconds, nx=True))


async def _forget(key: str) -> None:
    """The request got no answer (rate limited, failed): asking again must work."""
    await redis_client().delete(key)
