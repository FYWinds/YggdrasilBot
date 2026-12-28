"""Background job files and processes inside a workspace, through ``/opt/ygg/ygg`` and small POSIX shell helpers:
what the runner (``yggdrasil.domain.jobs.runner``) starts, polls, stops and reads jobs with."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from yggdrasil.domain.jobs import omp
from yggdrasil.sandbox.backend import SandboxdWorkspace
from yggdrasil.sandbox.errors import SandboxError
from yggdrasil.sandbox.state import random_id

_SEND_INLINE = 32 * 1024  # frames larger than this go through a file (``ygg rpc send --file``)

# The same rules as ``clean`` of the in-sandbox helper (sandbox/lib/ygg/_common.py), which ``sh`` and ``py`` use.
_ANSI = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\)?"
    r"|\x1b[ -/]*[0-~]"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)

# $1 job dir, $2 byte offset and $3 max bytes of omp's events (a command job has none). Exit 3: the dir is gone.
# The exit file is read first, so events read after it are complete when the job has ended. A supervisor that
# is gone without an exit file was SIGKILLed (no chance to write it): reported as signal 9.
_POLL_SCRIPT = (
    '[ -d "$1" ] || exit 3; '
    'if [ -f "$1/exit" ]; then cat -- "$1/exit"; '
    'else p=$(cat -- "$1/pid" 2>/dev/null); '
    'if [ -n "$p" ] && ! kill -0 "$p" 2>/dev/null; then '
    'if [ -f "$1/exit" ]; then cat -- "$1/exit"; else printf \'{"exit":null,"signal":9}\'; fi; fi; fi; '
    'printf "\\0"; '
    'tail -c +"$(($2 + 1))" -- "$1/events.jsonl" 2>/dev/null | head -c "$3"; exit 0'
)
# $1 file, $2 head bytes, $3 tail bytes: "<size>\n" + head + tail (the tail never overlaps the head).
_OUTPUT_SCRIPT = (
    '[ -f "$1" ] || { printf "0\\n"; exit 0; }; s=$(stat -c %s -- "$1"); printf "%s\\n" "$s"; '
    'head -c "$2" -- "$1"; r=$((s - $2)); [ "$r" -gt "$3" ] && r=$3; '
    '[ "$r" -gt 0 ] && tail -c "$r" -- "$1"; exit 0'
)
_SIZE_SCRIPT = '[ -f "$1" ] || exit 3; stat -L -c %s -- "$1"'


def clean_output(raw: bytes) -> str:
    """Terminal output as plain text: UTF-8 with replacement, escapes and control characters stripped (Postgres
    rejects NUL), ``\\r`` progress bars collapsed to their last state."""
    text = _ANSI.sub("", raw.decode("utf-8", errors="replace")).replace("\r\n", "\n")
    return "\n".join(
        next((part for part in reversed(line.split("\r")) if part), "") if "\r" in line else line
        for line in text.split("\n")
    )


@dataclass(frozen=True)
class Output:
    text: str
    size: int


class JobOps:
    """The files and processes of the job in ``directory``, through ``/opt/ygg/ygg`` and small shell helpers; for an
    agent job also omp's ``RpcChannel``."""

    def __init__(self, backend: SandboxdWorkspace, directory: str) -> None:
        self._b = backend
        self._dir = directory

    async def write(self, path: str, data: bytes) -> None:
        await self._b.write_bytes(path, data)

    async def start_sh(self) -> int:
        return int((await self._b.ygg("sh", "start", self._dir, once=True))["pid"])

    async def start_rpc(self, argv: list[str], env: dict[str, str], *, cwd: str) -> int:
        args = ["rpc", "start", self._dir, "--cwd", cwd]
        for key, value in env.items():
            args += ["--env", f"{key}={value}"]
        return int((await self._b.ygg(*args, "--", *argv, once=True))["pid"])

    async def kill(self) -> None:
        await self._b.ygg("proc", "kill", self._dir, seconds=20)

    async def send(self, frame: dict[str, Any]) -> None:
        text = json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode()) <= _SEND_INLINE:
            await self._b.ygg("rpc", "send", self._dir, "--json", text, once=True)
            return
        path = f"{self._dir}/send-{random_id(6)}.json"
        await self.write(path, text.encode())
        await self._b.ygg("rpc", "send", self._dir, "--file", path, once=True)

    async def close_stdin(self) -> None:
        await self._b.ygg("rpc", "close", self._dir)

    async def poll(self, offset: int = 0, limit: int = 0) -> omp.Poll:
        result = await self._b.exec(
            ["/bin/sh", "-c", _POLL_SCRIPT, "sh", self._dir, str(offset), str(limit)], seconds=30
        )
        if result.exit_code == 3:
            return omp.Poll(gone=True, exit=None, data=b"")
        if result.exit_code != 0:
            raise SandboxError(f"读任务状态失败：{result.stderr.decode('utf-8', 'replace')[:300]}")
        raw_exit, _, data = result.stdout.partition(b"\0")
        return omp.Poll(gone=False, exit=parse_exit(raw_exit), data=data)

    async def output(self, path: str, *, head: int, tail: int) -> Output:
        result = await self._b.exec(["/bin/sh", "-c", _OUTPUT_SCRIPT, "sh", path, str(head), str(tail)], seconds=30)
        first, _, rest = result.stdout.partition(b"\n")
        size = int(first) if first.strip().isdigit() else 0
        head_bytes = rest[: min(head, size)]
        tail_bytes = rest[min(head, size) :]
        text = clean_output(head_bytes)
        if tail_bytes:
            gap = size - len(head_bytes) - len(tail_bytes)
            text += f"\n…（中间省略 {gap} 字节）…\n" if size > head + tail else ""
            text += clean_output(tail_bytes)
        return Output(text=text, size=size)

    async def stderr_tail(self, limit: int) -> str:
        return (await self.output(f"{self._dir}/stderr.log", head=0, tail=limit * 3)).text[-limit:]

    async def file_size(self, path: str) -> int | None:
        result = await self._b.exec(["/bin/sh", "-c", _SIZE_SCRIPT, "sh", path], seconds=20)
        out = result.stdout.decode().strip()
        return int(out) if result.exit_code == 0 and out.isdigit() else None


def parse_exit(raw: bytes) -> omp.ExitInfo | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return omp.ExitInfo(exit=None, signal=None)
    code, sig = data.get("exit"), data.get("signal")
    return omp.ExitInfo(exit=code if isinstance(code, int) else None, signal=sig if isinstance(sig, int) else None)
