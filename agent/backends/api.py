"""API-key backend: wraps the hand-written loop in agent/loop.py."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

from agent.config import Config
from agent.events import Approver, ErrorEvent, Event, Text, ToolCall, ToolResult, TurnDone
from agent.loop import Agent, AgentEvent
from agent.modes import Mode
from agent.usage import Usage

_DONE = object()


class ApiBackend:
    """Runs agent.loop.Agent in a worker thread and turns its callbacks into events."""

    name = "api"

    def __init__(self, config: Config, mode: Mode, client: Any | None = None) -> None:
        self.config = config
        self.mode = mode
        self._client = client
        self._agent: Agent | None = None

    @property
    def session_usage(self) -> Usage:
        return self._agent.tracker.session if self._agent else Usage()

    async def start(self) -> None:
        if self._agent is None:
            self._agent = Agent(self.config, self.mode, client=self._client)

    async def send(self, message: str, approve: Approver) -> AsyncIterator[Event]:
        await self.start()
        assert self._agent is not None
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Any] = asyncio.Queue()
        put = lambda item: loop.call_soon_threadsafe(queue.put_nowait, item)  # noqa: E731

        def on_event(e: AgentEvent) -> None:
            if e.kind == "tool_call":
                put(ToolCall(id="", name=e.tool, input=e.input))
            else:
                put(ToolResult(id="", name=e.tool, output=e.output or "", is_error=e.is_error))

        def sync_approve(tool: str, args: dict[str, Any]) -> str:
            return asyncio.run_coroutine_threadsafe(approve(tool, args), loop).result()

        def work() -> None:
            import anthropic

            agent = self._agent
            agent.on_event, agent.approve = on_event, sync_approve
            try:
                result = agent.run(message)
                if result.text:
                    put(Text(result.text))
                put(TurnDone(result.stop_reason, result.steps, result.usage))
            except anthropic.AuthenticationError:
                put(ErrorEvent("Authentication failed. Check ANTHROPIC_API_KEY in .env.", fatal=True))
            except TypeError as e:
                if "authentication" not in str(e):
                    raise
                put(ErrorEvent("No Anthropic API key found. Add ANTHROPIC_API_KEY to .env.", fatal=True))
            except anthropic.RateLimitError:
                put(ErrorEvent("Rate limited. Wait a moment and try again."))
            except anthropic.APIConnectionError:
                put(ErrorEvent("Couldn't reach the API. Check your connection."))
            except anthropic.APIStatusError as e:
                put(ErrorEvent(f"API error {e.status_code}: {e.message}"))
            finally:
                put(_DONE)

        worker = loop.run_in_executor(None, work)
        while (item := await queue.get()) is not _DONE:
            yield item
        await worker

    async def interrupt(self) -> None:
        if self._agent:
            self._agent.interrupt()

    async def reset(self) -> None:
        if self._agent:
            self._agent.reset()

    async def close(self) -> None:
        pass
