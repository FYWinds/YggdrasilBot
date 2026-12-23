"""Input filter: regular expressions that refuse a request before any model reads it."""

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from pydantic_ai.messages import ModelMessage, ModelRequest, TextContent, UserContent, UserPromptPart

from yggdrasil.settings import InputFilterSettings


@dataclass(frozen=True, slots=True)
class Hit:
    pattern: str
    line: str


def prompt_texts(prompt: str | Sequence[UserContent], history: Iterable[ModelMessage] = ()) -> Iterator[str]:
    """Every text of the user prompts a run sends: its own, then the ones of the conversation it goes on from."""
    yield from _texts(prompt)
    for message in history:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    yield from _texts(part.content)


def _texts(content: str | Sequence[UserContent]) -> Iterator[str]:
    for item in [content] if isinstance(content, str) else content:
        if isinstance(item, str):
            yield item
        elif isinstance(item, TextContent):
            yield item.content


def first_hit(cfg: InputFilterSettings, texts: Iterable[str]) -> Hit | None:
    """The first line of ``texts`` that a pattern matches; each line is searched on its own."""
    if not cfg.enabled or not cfg.patterns:
        return None
    patterns = [re.compile(p, re.IGNORECASE) for p in cfg.patterns]
    for text in texts:
        for line in text.splitlines():
            for pattern in patterns:
                if pattern.search(line):
                    return Hit(pattern.pattern, line)
    return None
