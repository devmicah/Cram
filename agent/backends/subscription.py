"""Subscription backend: Claude Agent SDK, signed in with your Claude account.

The agent gets *only* this project's tools (no built-in file editing or shell),
our own system prompt (not Claude Code's), and no user/project settings files.
"""

from __future__ import annotations

import asyncio
import os
import warnings
from typing import Any, AsyncIterator, Callable

from claude_agent_sdk import (
    AssistantMessage,
    CanUseToolShadowedWarning,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLINotFoundError,
    ProcessError,
    ResultMessage,
    SdkMcpTool,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    tool,
)
from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

from agent.config import PROJECT_ROOT, Config
from agent.events import Approver, ErrorEvent, Event, Text, TextDelta, ToolCall, ToolResult, TurnDone
from agent.modes import Mode
from agent.prompt_builder import build_system_prompt
from agent.tools.base import Tool, ToolInputError
from agent.tools.registry import get_tools
from agent.usage import Usage

# Tools in allowed_tools skip can_use_tool on purpose: only needs_approval tools ask.
warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)

SERVER = "cram"
PREFIX = f"mcp__{SERVER}__"
LOGIN_HINT = "Not signed in. Run `cram login` and sign in with your Claude account."
_ERROR_TEXT = {
    "authentication_failed": LOGIN_HINT,
    "billing_error": "Your Claude plan can't serve this request (billing/plan issue).",
    "rate_limit": "You've hit your plan's usage limit. Wait for it to reset, or switch to a smaller model.",
    "server_error": "Claude had a server error. Try again.",
}


def to_sdk_tool(t: Tool) -> SdkMcpTool[Any]:
    """Adapt one of our tools to an in-process SDK MCP tool."""

    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        try:
            out = await asyncio.to_thread(t.run, args)
            return {"content": [{"type": "text", "text": out}]}
        except ToolInputError as e:
            return {"content": [{"type": "text", "text": f"Error: invalid arguments: {e}"}], "is_error": True}
        except Exception as e:  # tool bugs become readable errors
            return {"content": [{"type": "text", "text": f"Error: {type(e).__name__}: {e}"}], "is_error": True}

    return tool(t.name, t.description, t.input_schema)(handler)


def _result_text(content: Any) -> str:
    """Flatten a tool_result content payload to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content if isinstance(c, dict))


class Translator:
    """Turns SDK messages into our events. One instance per turn."""

    def __init__(self, interrupted: Callable[[], bool] = lambda: False, prior: Usage | None = None) -> None:
        self._streamed = False
        self.prior = prior or Usage()   # session totals before this turn (SDK totals are cumulative)
        self.session_totals: Usage | None = None
        self._tool_names: dict[str, str] = {}
        self._interrupted = interrupted

    def translate(self, msg: Any) -> list[Event]:
        """Map one SDK message to zero or more events."""
        if isinstance(msg, StreamEvent):
            if msg.parent_tool_use_id:
                return []
            ev = msg.event
            delta = ev.get("delta", {}) if ev.get("type") == "content_block_delta" else {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                self._streamed = True
                return [TextDelta(delta["text"])]
            return []

        if isinstance(msg, AssistantMessage):
            if msg.parent_tool_use_id:
                return []
            out: list[Event] = []
            if msg.error:
                fatal = msg.error in ("authentication_failed", "billing_error")
                out.append(ErrorEvent(_ERROR_TEXT.get(msg.error, f"Claude error: {msg.error}"), fatal=fatal))
            for b in msg.content:
                if msg.error and isinstance(b, TextBlock):
                    continue  # the CLI's own error text ("Please run /login") would confuse
                if isinstance(b, TextBlock) and not self._streamed and b.text.strip():
                    out.append(Text(b.text))
                elif isinstance(b, ToolUseBlock):
                    name = b.name.removeprefix(PREFIX)
                    self._tool_names[b.id] = name
                    out.append(ToolCall(b.id, name, b.input))
            self._streamed = False
            return out

        if isinstance(msg, UserMessage) and isinstance(msg.content, list):
            return [
                ToolResult(b.tool_use_id, self._tool_names.get(b.tool_use_id, "?"), _result_text(b.content),
                           bool(b.is_error))
                for b in msg.content
                if isinstance(b, ToolResultBlock) and b.tool_use_id in self._tool_names
            ]

        if isinstance(msg, ResultMessage):
            usage = self._turn_usage(msg)
            return [TurnDone(self._stop_reason(msg), msg.num_turns or 0, usage, "; ".join(msg.errors or []))]
        return []

    def _turn_usage(self, msg: ResultMessage) -> Usage:
        """This turn's usage = session totals now minus session totals before the turn.

        `model_usage` (per model, cumulative, includes every step) is preferred; `usage`
        only covers the turn's last API call, so it's a fallback.
        """
        if msg.model_usage:
            mu = [dict(m) for m in msg.model_usage.values()]
            totals = Usage(
                input_tokens=sum(m.get("inputTokens", 0) for m in mu),
                output_tokens=sum(m.get("outputTokens", 0) for m in mu),
                cache_read_tokens=sum(m.get("cacheReadInputTokens", 0) for m in mu),
                cache_write_tokens=sum(m.get("cacheCreationInputTokens", 0) for m in mu),
                cost_usd=msg.total_cost_usd if msg.total_cost_usd is not None
                else sum(m.get("costUSD", 0.0) for m in mu),
            )
            self.session_totals = totals
            p = self.prior
            return Usage(
                input_tokens=max(totals.input_tokens - p.input_tokens, 0),
                output_tokens=max(totals.output_tokens - p.output_tokens, 0),
                cache_read_tokens=max(totals.cache_read_tokens - p.cache_read_tokens, 0),
                cache_write_tokens=max(totals.cache_write_tokens - p.cache_write_tokens, 0),
                cost_usd=max(totals.cost_usd - p.cost_usd, 0.0),
                calls=msg.num_turns or 0,
            )
        u = msg.usage or {}
        cost = None if msg.total_cost_usd is None else max(msg.total_cost_usd - self.prior.cost_usd, 0.0)
        if msg.total_cost_usd is not None:
            self.session_totals = Usage(cost_usd=msg.total_cost_usd)
        return Usage(
            input_tokens=u.get("input_tokens", 0) or 0, output_tokens=u.get("output_tokens", 0) or 0,
            cache_read_tokens=u.get("cache_read_input_tokens", 0) or 0,
            cache_write_tokens=u.get("cache_creation_input_tokens", 0) or 0,
            cost_usd=cost or 0.0, calls=msg.num_turns or 0, unpriced_calls=0 if cost is not None else 1,
        )

    def _stop_reason(self, msg: ResultMessage) -> str:
        if self._interrupted():
            return "interrupted"
        if msg.subtype == "error_max_turns":
            return "max_steps"
        if msg.subtype != "success" or msg.is_error:
            return "error"
        if msg.stop_reason in ("refusal", "max_tokens"):
            return msg.stop_reason
        return "final"


class SubscriptionBackend:
    """Agent SDK backend. Create a new instance to switch modes."""

    name = "subscription"

    def __init__(self, config: Config, mode: Mode, client_factory: Callable[..., Any] = ClaudeSDKClient) -> None:
        self.config = config
        self.mode = mode
        self.tools = get_tools(mode.tools)
        self.system = build_system_prompt(mode.name, config.prompts_dir)
        self.session_usage = Usage()
        self._factory = client_factory
        self._client: Any = None
        self._approve: Approver | None = None
        self._always: set[str] = set()
        self._interrupted = False
        self._sdk_totals = Usage()

    def options(self) -> ClaudeAgentOptions:
        """SDK options: our tools only, our prompt only, approvals routed to the UI."""
        server = create_sdk_mcp_server(name=SERVER, tools=[to_sdk_tool(t) for t in self.tools])
        auto = [PREFIX + t.name for t in self.tools if t.name not in self.mode.needs_approval]
        return ClaudeAgentOptions(
            tools=[],                      # no built-in Claude Code tools: no file writes, no shell
            mcp_servers={SERVER: server},
            allowed_tools=auto,            # these run without asking
            permission_mode="default",     # everything else goes through can_use_tool
            can_use_tool=self._can_use_tool,
            system_prompt=self.system,     # replaces Claude Code's prompt entirely
            setting_sources=[],            # ignore ~/.claude and project settings/CLAUDE.md
            model=self.config.model,
            effort=self.config.effort,
            max_turns=self.config.max_steps,
            include_partial_messages=True,
            cwd=str(PROJECT_ROOT),
            env={"ENABLE_TOOL_SEARCH": "false"},  # few tools: load them up front
        )

    async def start(self) -> None:
        if self._client is not None:
            return
        # An API key in the environment would bill the API instead of your plan.
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self._client = self._factory(options=self.options())
        await self._client.connect()

    async def send(self, message: str, approve: Approver) -> AsyncIterator[Event]:
        self._approve, self._interrupted = approve, False
        try:
            await self.start()
            await self._client.query(message)
        except CLINotFoundError:
            yield ErrorEvent("Claude Code CLI not found. Reinstall with `uv sync`.", fatal=True)
            return
        except ProcessError as e:
            yield ErrorEvent(f"Claude process failed (exit {e.exit_code}). {LOGIN_HINT}", fatal=True)
            return
        translator = Translator(lambda: self._interrupted, prior=self._sdk_totals)
        async for msg in self._client.receive_response():  # don't break early (SDK cleanup)
            for event in translator.translate(msg):
                if isinstance(event, TurnDone):
                    self.session_usage.add(event.usage)
                    if translator.session_totals is not None:
                        self._sdk_totals = translator.session_totals
                yield event

    async def _can_use_tool(self, name: str, args: dict[str, Any], ctx: ToolPermissionContext
                            ) -> PermissionResultAllow | PermissionResultDeny:
        short = name.removeprefix(PREFIX)
        if short not in self.mode.tools:
            return PermissionResultDeny(message=f"'{short}' isn't available in {self.mode.name} mode.")
        if short not in self._always and self._approve is not None:
            decision = await self._approve(short, args)
            if decision == "deny":
                return PermissionResultDeny(message="The student declined this tool call. Continue without it.")
            if decision == "always":
                self._always.add(short)
        return PermissionResultAllow(updated_input=args)

    async def interrupt(self) -> None:
        if self._client is not None:
            self._interrupted = True
            await self._client.interrupt()

    async def reset(self) -> None:
        await self.close()

    async def close(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            self._sdk_totals = Usage()  # a new client starts a new SDK session
            await client.disconnect()
