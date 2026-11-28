"""The interface every backend implements."""

from __future__ import annotations

from typing import AsyncIterator, Protocol

from agent.events import Approver, Event
from agent.modes import Mode
from agent.usage import Usage


class Backend(Protocol):
    """Runs one conversation in one mode. Create a new backend to switch modes."""

    name: str
    mode: Mode
    session_usage: Usage

    async def start(self) -> None:
        """Connect / warm up. Safe to call once before the first send."""

    def send(self, message: str, approve: Approver) -> AsyncIterator[Event]:
        """Run one user turn, yielding events until (and including) TurnDone."""

    async def interrupt(self) -> None:
        """Ask the running turn to stop as soon as possible."""

    async def reset(self) -> None:
        """Start a fresh conversation in the same mode."""

    async def close(self) -> None:
        """Release resources."""
