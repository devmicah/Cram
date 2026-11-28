"""UI-agnostic tool-calling agent loop over the Anthropic Messages API."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Any, Callable, Literal

from agent.config import Config
from agent.modes import Mode
from agent.prompt_builder import build_system_prompt
from agent.tools.base import Tool, ToolInputError
from agent.tools.registry import get_tools
from agent.usage import Usage, UsageTracker

StopReason = Literal["final", "max_steps", "max_tokens", "refusal", "interrupted"]
SyncApprover = Callable[[str, dict[str, Any]], str]  # returns "allow" | "deny" | "always"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
STEP_LIMIT_NOTE = (
    "[Step limit reached. Don't call any more tools. Give the student your best answer "
    "with what you have so far, and say what you couldn't finish.]"
)


@dataclass
class AgentEvent:
    """Progress notification for UIs: a tool call starting or finishing."""

    kind: Literal["tool_call", "tool_result"]
    tool: str
    input: dict[str, Any]
    output: str | None = None
    is_error: bool = False


@dataclass
class TurnResult:
    """Outcome of one user turn."""

    text: str
    stop_reason: StopReason
    steps: int
    usage: Usage = field(default_factory=Usage)


class Agent:
    """Holds one conversation and runs the model/tool loop for each user message."""

    def __init__(
        self,
        config: Config,
        mode: Mode,
        client: Any | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
        approve: SyncApprover | None = None,
    ) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self.config = config
        self.mode = mode
        self.client = client
        self.on_event = on_event
        self.approve = approve
        self._always_allowed: set[str] = set()
        self._stop = threading.Event()
        self.system = build_system_prompt(mode.name, config.prompts_dir)
        self.tools: dict[str, Tool] = {t.name: t for t in get_tools(mode.tools)}
        self.tracker = UsageTracker(config.pricing)
        self.messages: list[dict[str, Any]] = []

    def reset(self) -> None:
        """Forget the conversation (session usage totals are kept)."""
        self.messages = []

    def interrupt(self) -> None:
        """Stop the running turn before its next model call (thread-safe)."""
        self._stop.set()

    def run(self, user_message: str) -> TurnResult:
        """Send a user message and loop until a final answer or the step limit."""
        self._stop.clear()
        start = len(self.messages)
        self.messages.append({"role": "user", "content": user_message})
        usage = Usage()
        steps = 0
        try:
            while True:
                if self._stop.is_set() and steps > 0:
                    return TurnResult("[Interrupted.]", "interrupted", steps, usage)
                if steps >= self.config.max_steps:
                    return self._wrap_up(steps, usage)
                response = self._create()
                steps += 1
                usage.add(self.tracker.record(response.model, response.usage))
                # Append the full content (thinking, fallback blocks, tool_use) unchanged.
                self.messages.append({"role": "assistant", "content": response.content})

                if response.stop_reason == "tool_use":
                    self.messages.append({"role": "user", "content": self._run_tools(response.content)})
                    continue
                if response.stop_reason == "pause_turn":
                    continue
                return self._finish(response, steps, usage)
        except Exception:
            if steps == 0:
                del self.messages[start:]  # nothing happened; let the user retry cleanly
            raise

    # -- internals -------------------------------------------------------

    def _create(self, allow_tools: bool = True) -> Any:
        """Make one API call with the current history."""
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": self.system,
            "messages": self.messages,
            "output_config": {"effort": self.config.effort},
            "cache_control": {"type": "ephemeral"},  # auto-cache the growing prefix
        }
        if self.tools:
            # Always send the same tool list (cache-friendly); disable via tool_choice instead.
            kwargs["tools"] = [t.to_api() for t in self.tools.values()]
            kwargs["tool_choice"] = {"type": "auto" if allow_tools else "none"}
        if self.config.fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return self.client.beta.messages.create(**kwargs)

    def _run_tools(self, content: list[Any]) -> list[dict[str, Any]]:
        """Execute every tool_use block; return all tool_result blocks for one user message."""
        results = []
        for block in content:
            if getattr(block, "type", None) != "tool_use":
                continue
            args = block.input if isinstance(block.input, dict) else {}
            self._emit(AgentEvent("tool_call", block.name, args))
            output, is_error = self._call_tool(block.name, block.input)
            self._emit(AgentEvent("tool_result", block.name, args, output, is_error))
            result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block.id, "content": output}
            if is_error:
                result["is_error"] = True
            results.append(result)
        return results

    def _call_tool(self, name: str, args: Any) -> tuple[str, bool]:
        """Run one tool, turning any failure into an error result the model can read."""
        tool = self.tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'.", True
        if name in self.mode.needs_approval and name not in self._always_allowed and self.approve:
            decision = self.approve(name, args if isinstance(args, dict) else {})
            if decision == "deny":
                return "The student declined this tool call. Continue without it.", True
            if decision == "always":
                self._always_allowed.add(name)
        try:
            return tool.run(args), False
        except ToolInputError as e:
            return f"Error: invalid arguments for {name}: {e}", True
        except Exception as e:  # tool bugs shouldn't kill the session
            return f"Error: {name} failed: {type(e).__name__}: {e}", True

    def _finish(self, response: Any, steps: int, usage: Usage) -> TurnResult:
        """Build the TurnResult for a non-tool stop, keeping history valid."""
        self._close_dangling_tool_uses(response.content)
        text = _text_of(response.content)
        reason = response.stop_reason
        if reason == "refusal":
            return TurnResult(text or "(The model declined this request.)", "refusal", steps, usage)
        if reason == "max_tokens":
            return TurnResult(text + "\n\n[Response cut off at max_tokens.]", "max_tokens", steps, usage)
        return TurnResult(text, "final", steps, usage)

    def _wrap_up(self, steps: int, usage: Usage) -> TurnResult:
        """Step limit hit: ask for a final answer with tools disabled."""
        last = self.messages[-1]
        if last["role"] == "user" and isinstance(last["content"], list):
            last["content"].append({"type": "text", "text": STEP_LIMIT_NOTE})
        else:
            self.messages.append({"role": "user", "content": STEP_LIMIT_NOTE})
        response = self._create(allow_tools=False)
        usage.add(self.tracker.record(response.model, response.usage))
        self.messages.append({"role": "assistant", "content": response.content})
        self._close_dangling_tool_uses(response.content)
        return TurnResult(_text_of(response.content), "max_steps", steps + 1, usage)

    def _close_dangling_tool_uses(self, content: list[Any]) -> None:
        """If a response ended with tool_use blocks we won't run, answer them so the next call is valid."""
        pending = [b for b in content if getattr(b, "type", None) == "tool_use"]
        if pending:
            self.messages.append({
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": b.id, "content": "Not run: turn ended.", "is_error": True}
                    for b in pending
                ],
            })

    def _emit(self, event: AgentEvent) -> None:
        if self.on_event:
            self.on_event(event)


def _text_of(content: list[Any]) -> str:
    """Join the text blocks of a response."""
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text").strip()
