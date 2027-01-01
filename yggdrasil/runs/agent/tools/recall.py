"""Recalling the bot's own messages in a group. Anyone there may ask for it; nobody else's message is ever touched."""

import asyncio

from pydantic_ai import RunContext

from yggdrasil.core.errors import ToolError
from yggdrasil.domain.chat.history import find_by_ids
from yggdrasil.qq.client import QQ
from yggdrasil.qq.model import QQError
from yggdrasil.runs.agent.deps import Deps
from yggdrasil.runs.agent.tools.base import chat_tool, group_of
from yggdrasil.runs.execution import recalls

_NOTICE_WAIT_S = 3.0
_POLL_S = 0.1


async def take_back(qq: QQ, group_id: int, user_id: int, message_id: int) -> str | None:
    """Recall the group message with this QQ id; None when it is gone, else why not. QQ refuses what is too old (2
    minutes, unless the bot is a group admin), and Yogurt reports that as a success: only QQ's recall notice counts."""
    with recalls.watch(group_id, message_id) as notice:
        try:
            await qq.recall(group_id=group_id, user_id=user_id, message_id=message_id)
        except QQError as e:
            return str(e)
        for _ in range(round(_NOTICE_WAIT_S / _POLL_S)):
            if notice.stopped:
                return None
            await asyncio.sleep(_POLL_S)
    return "QQ 没有撤掉它，多半是发出超过 2 分钟了"


@chat_tool("recall_message")
async def recall_message(ctx: RunContext[Deps], message_ids: list[int] | None = None) -> str:
    """撤回你自己在本群发过的消息，可以一次撤多条；群里谁都可以要求你撤，别人发的撤不了。只在请求明确要你撤回、删掉消息时用，
    只是批评内容、没要求撤回时不要用。message_ids 是要撤的消息编号（#id），不填就是请求回复的那条。
    全部撤掉后选 mode=done，不要再发消息；有没撤成的就照实说明是哪条、为什么。"""
    deps = ctx.deps
    group_id = group_of(ctx)
    targets: dict[str, int] = {}
    failed: list[str] = []
    if message_ids:
        found = await find_by_ids(group_id, message_ids)
        for i in dict.fromkeys(message_ids):
            if (m := found.get(i)) is None:
                failed.append(f"#{i}：没有这条消息，或者已经撤回了")
            elif not m.is_self:
                failed.append(f"#{i}：不是你发的")
            else:
                targets[f"#{i}"] = m.qq_message_id
    elif deps.answer_message_id is not None:
        targets["被回复的那条"] = deps.answer_message_id
    else:
        raise ToolError("请求没有回复你的消息：用 message_ids 指明要撤哪几条")
    results = await asyncio.gather(*(take_back(deps.qq, group_id, deps.user_id, qq_id) for qq_id in targets.values()))
    done: list[str] = []
    for (ref, qq_id), error in zip(targets.items(), results, strict=True):
        if error is None:
            done.append(ref)
            deps.actions.append(f"recall {qq_id}")
        else:
            failed.append(f"{ref}：{error}")
    if not done:
        raise ToolError("没撤成。" + "；".join(failed))
    return f"已撤回 {'、'.join(done)}" + (f"。没撤成：{'；'.join(failed)}" if failed else "")
