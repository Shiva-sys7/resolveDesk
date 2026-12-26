from dataclasses import dataclass, field
from typing import Any, Protocol

from ..pricing import Usage


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class ModelTurn:
    tool_calls: list[ToolCall]
    stop_reason: str = "tool_use"
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    raw: Any = None  # provider-native content, sent back unchanged on the next step


class Session(Protocol):
    def step(self, messages: list[dict]) -> ModelTurn: ...


class Provider(Protocol):
    model: str

    def start(self, system: str, tools: list[dict]) -> Session: ...


class PermanentError(Exception):
    """Retrying won't help, for example a malformed request or a bad key."""
