"""Events a backend streams to any UI (CLI today, web/Discord later)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Union

from agent.usage import Usage

StopReason = Literal["final", "max_steps", "max_tokens", "refusal", "interrupted", "error"]
Decision = Literal["allow", "deny", "always"]


@dataclass
class TextDelta:
    """A streamed chunk of the assistant's answer."""

    text: str


@dataclass
class Text:
    """A complete text block (from backends that don't stream)."""

    text: str


@dataclass
class ToolCall:
    """The agent is calling a tool."""

    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ToolResult:
    """A tool finished."""

    id: str
    name: str
    output: str
    is_error: bool = False


@dataclass
class TurnDone:
    """The turn ended. `usage.cost_usd` is an estimate."""

    stop_reason: StopReason
    steps: int
    usage: Usage = field(default_factory=Usage)
    detail: str = ""


@dataclass
class ErrorEvent:
    """A recoverable problem worth showing (auth, rate limit, API error)."""

    message: str
    fatal: bool = False


Event = Union[TextDelta, Text, ToolCall, ToolResult, TurnDone, ErrorEvent]

# UI callback asked before a tool that needs approval runs.
Approver = Callable[[str, dict[str, Any]], Awaitable[Decision]]
