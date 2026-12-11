"""Private notifications sent to superusers."""

from yggdrasil.core.log import LOGGER
from yggdrasil.qq import segments as seg
from yggdrasil.qq.client import QQ
from yggdrasil.runtime import snapshot


async def notify_admins(qq: QQ, text: str) -> None:
    for uid in snapshot().superusers:
        try:
            await qq.send(group_id=None, user_id=uid, segments=[seg.text(text)])
        except Exception as e:
            LOGGER.warning("notify admin {} failed: {}", uid, e)
