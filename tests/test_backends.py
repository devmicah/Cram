"""Offline tests for both backends, slash commands, and the REPL event handling."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, AsyncIterator

import pytest

from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from rich.console import Console

from agent.backends.api import ApiBackend
from agent.backends.subscription import PREFIX, SubscriptionBackend, Translator, to_sdk_tool
from agent.config import Config, Price
from agent.events import ErrorEvent, Text, TextDelta, ToolCall, ToolResult, TurnDone
from agent.modes import Mode
from agent.tools.registry import all_tools
from agent.usage import Usage
from cli.commands import SlashCompleter, parse
from cli.repl import Repl
from tests.test_loop import FakeClient, response, text, tool_use

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Config(model="test-model", prompts_dir=ROOT / "prompts",
                pricing={"test-model": Price(4.0, 20.0, 0.2, 5.0)})
CHAT = Mode("chat", ("get_current_time",))


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def collect(gen: AsyncIterator[Any]) -> list[Any]:
    return [e async for e in gen]


async def allow(tool: str, args: dict[str, Any]) -> str:
    return "allow"


# -- subscription translator ---------------------------------------------------

def stream(text_: str) -> StreamEvent:
    return StreamEvent(uuid="u", session_id="s",
                       event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text_}})


def result(**kw: Any) -> ResultMessage:
    base = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=2, session_id="s",
                total_cost_usd=0.01, usage={"input_tokens": 100, "output_tokens": 20})
    return ResultMessage(**(base | kw))


def test_translator_streams_text_without_duplicating_it() -> None:
    t = Translator()
    events = t.translate(stream("Hel")) + t.translate(stream("lo"))
    events += t.translate(AssistantMessage(content=[TextBlock("Hello")], model="m"))
    assert events == [TextDelta("Hel"), TextDelta("lo")]


def test_translator_unstreamed_text_and_tools() -> None:
    t = Translator()
    events = t.translate(AssistantMessage(
        content=[TextBlock("Checking."), ToolUseBlock("t1", PREFIX + "get_current_time", {})], model="m"))
    events += t.translate(UserMessage(content=[ToolResultBlock("t1", [{"type": "text", "text": "Friday"}])]))
    assert events == [Text("Checking."), ToolCall("t1", "get_current_time", {}),
                      ToolResult("t1", "get_current_time", "Friday", False)]


def test_translator_result_usage_and_stop_reasons() -> None:
    done = Translator().translate(result())[0]
    assert isinstance(done, TurnDone) and done.stop_reason == "final" and done.steps == 2
    assert done.usage.input_tokens == 100 and done.usage.cost_usd == 0.01
    assert Translator().translate(result(subtype="error_max_turns", is_error=True))[0].stop_reason == "max_steps"
    assert Translator(lambda: True).translate(result())[0].stop_reason == "interrupted"


def test_translator_auth_error_is_fatal() -> None:
    ev = Translator().translate(AssistantMessage(content=[], model="m", error="authentication_failed"))[0]
    assert isinstance(ev, ErrorEvent) and ev.fatal and "cram login" in ev.message


def test_subscription_options_lock_down_tools() -> None:
    opts = SubscriptionBackend(CONFIG, CHAT).options()
    assert opts.tools == []                      # no built-in file/shell tools
    assert opts.setting_sources == []            # no ~/.claude settings or CLAUDE.md
    assert opts.system_prompt.startswith("# Academic integrity")
    assert opts.allowed_tools == [PREFIX + "get_current_time"]
    assert opts.effort == "medium" and opts.max_turns == CONFIG.max_steps


def test_subscription_permission_gate() -> None:
    mode = Mode("chat", ("get_current_time",), needs_approval=("get_current_time",))
    backend = SubscriptionBackend(CONFIG, mode)
    asked: list[str] = []

    async def deny_then_always(tool: str, args: dict[str, Any]) -> str:
        asked.append(tool)
        return "deny" if len(asked) == 1 else "always"

    backend._approve = deny_then_always
    gate = backend._can_use_tool
    assert isinstance(run(gate(PREFIX + "get_current_time", {}, None)), PermissionResultDeny)
    assert isinstance(run(gate(PREFIX + "get_current_time", {}, None)), PermissionResultAllow)
    assert isinstance(run(gate(PREFIX + "get_current_time", {}, None)), PermissionResultAllow)
    assert len(asked) == 2  # "always" stopped further prompts
    assert isinstance(run(gate("Bash", {"command": "ls"}, None)), PermissionResultDeny)


def test_sdk_tool_adapter_reports_errors() -> None:
    sdk_tool = to_sdk_tool(all_tools()["get_current_time"])
    ok = run(sdk_tool.handler({}))
    assert "weekday" in ok["content"][0]["text"] and "is_error" not in ok
    bad = run(sdk_tool.handler({"timezone": "Not/AZone"}))
    assert bad["is_error"] is True


def test_subscription_send_with_fake_client() -> None:
    class FakeSDKClient:
        def __init__(self, options: Any) -> None:
            self.options = options

        async def connect(self) -> None: ...
        async def disconnect(self) -> None: ...

        async def query(self, prompt: str) -> None:
            self.prompt = prompt

        async def receive_response(self) -> AsyncIterator[Any]:
            for m in (stream("Hi"), AssistantMessage(content=[TextBlock("Hi")], model="m"), result()):
                yield m

    backend = SubscriptionBackend(CONFIG, CHAT, client_factory=FakeSDKClient)
    events = run(collect(backend.send("hello", allow)))
    assert [type(e) for e in events] == [TextDelta, TurnDone]
    assert backend.session_usage.cost_usd == 0.01


# -- api backend ---------------------------------------------------------------

def test_api_backend_streams_loop_events() -> None:
    client = FakeClient([
        response([tool_use("get_current_time", {})], "tool_use"),
        response([text("It's Friday.")], "end_turn"),
    ])
    events = run(collect(ApiBackend(CONFIG, CHAT, client=client).send("day?", allow)))
    assert [type(e) for e in events] == [ToolCall, ToolResult, Text, TurnDone]
    assert events[-1].steps == 2


def test_api_backend_approval_denied() -> None:
    client = FakeClient([response([tool_use("get_current_time", {})], "tool_use"),
                         response([text("ok")], "end_turn")])
    mode = Mode("chat", ("get_current_time",), needs_approval=("get_current_time",))

    async def deny(tool: str, args: dict[str, Any]) -> str:
        return "deny"

    events = run(collect(ApiBackend(CONFIG, mode, client=client).send("day?", deny)))
    tool_result = next(e for e in events if isinstance(e, ToolResult))
    assert tool_result.is_error and "declined" in tool_result.output


# -- slash commands + REPL -----------------------------------------------------

def test_parse_slash_commands() -> None:
    assert parse("/study linear algebra") == ("study", "linear algebra")
    assert parse("/EXIT") == ("exit", "")
    assert parse("what is /usr?") is None
    assert parse("//not a command") is None


def test_completer() -> None:
    names = [c.text for c in SlashCompleter().get_completions(Document("/st"), CompleteEvent())]
    assert names == ["/study"]
    assert [c.text for c in SlashCompleter().get_completions(Document("/mode c"), CompleteEvent())] == ["chat"]
    assert list(SlashCompleter().get_completions(Document("hello"), CompleteEvent())) == []


class ScriptedBackend:
    """Backend stub for REPL tests."""

    name = "fake"

    def __init__(self, events: list[Any]) -> None:
        self.mode = CHAT
        self.session_usage = Usage()
        self.events = events
        self.closed = False

    async def start(self) -> None: ...

    async def send(self, message: str, approve: Any) -> AsyncIterator[Any]:
        for e in self.events:
            yield e

    async def interrupt(self) -> None: ...
    async def reset(self) -> None: ...

    async def close(self) -> None:
        self.closed = True


def make_repl(events: list[Any]) -> tuple[Repl, Console]:
    console = Console(record=True, width=100, force_terminal=False)
    repl = Repl(CONFIG, backend="api", console=console)
    repl.backend = ScriptedBackend(events)
    return repl, console


def test_repl_renders_a_turn() -> None:
    repl, console = make_repl([
        ToolCall("1", "get_current_time", {"timezone": "America/Chicago"}),
        ToolResult("1", "get_current_time", '{"weekday": "Friday"}'),
        TextDelta("It's **Friday**."),
        TurnDone("final", 2, Usage(input_tokens=1200, output_tokens=40, cost_usd=0.0056)),
    ])
    assert run(repl.handle("what day is it?")) is True
    out = console.export_text()
    assert "get_current_time" in out and "Friday" in out and "2 steps" in out
    assert repl.total.input_tokens == 1200


def test_repl_fatal_error_and_commands() -> None:
    repl, console = make_repl([ErrorEvent("Not signed in.", fatal=True)])
    assert run(repl.ask("hi")) is False
    assert run(repl.handle("/feedback hw.R")) is True
    assert "No such file" in console.export_text()
    assert run(repl.handle("/exit")) is False


def test_save_writes_last_answer(tmp_path: Path, monkeypatch: Any) -> None:
    import cli.repl as repl_mod

    monkeypatch.setattr(repl_mod, "PROJECT_ROOT", tmp_path)
    repl, _ = make_repl([TextDelta("# Eigen guide\n"), ToolCall("1", "search_materials", {}),
                         TextDelta("More."), TurnDone("final", 2)])
    assert repl.save() is None  # nothing yet
    run(repl.handle("study eigenvalues"))
    path = repl.save("eigen")
    assert path is not None and path.name.endswith("-chat-eigen.md")
    assert "# Eigen guide" in path.read_text() and "More." in path.read_text()


def test_subscription_cost_is_per_turn_not_cumulative() -> None:
    costs = iter([0.10, 0.12, 0.15])  # what the SDK reports: running session totals

    class FakeSDKClient:
        def __init__(self, options: Any) -> None: ...
        async def connect(self) -> None: ...
        async def disconnect(self) -> None: ...
        async def query(self, prompt: str) -> None: ...

        async def receive_response(self) -> AsyncIterator[Any]:
            yield result(total_cost_usd=next(costs))

    backend = SubscriptionBackend(CONFIG, CHAT, client_factory=FakeSDKClient)
    turns = [run(collect(backend.send("q", allow)))[-1].usage.cost_usd for _ in range(3)]
    assert turns == pytest.approx([0.10, 0.02, 0.03])
    assert backend.session_usage.cost_usd == pytest.approx(0.15)


def test_subscription_tokens_from_cumulative_model_usage() -> None:
    totals = iter([(100, 10, 0, 3000, 0.02), (104, 25, 3000, 3400, 0.03)])

    class FakeSDKClient:
        def __init__(self, options: Any) -> None: ...
        async def connect(self) -> None: ...
        async def disconnect(self) -> None: ...
        async def query(self, prompt: str) -> None: ...

        async def receive_response(self) -> AsyncIterator[Any]:
            i, o, cr, cw, cost = next(totals)
            yield result(total_cost_usd=cost, usage={"input_tokens": 1}, model_usage={"claude-opus-5-5": {
                "inputTokens": i, "outputTokens": o, "cacheReadInputTokens": cr,
                "cacheCreationInputTokens": cw, "costUSD": cost}})

    backend = SubscriptionBackend(CONFIG, CHAT, client_factory=FakeSDKClient)
    first = run(collect(backend.send("q", allow)))[-1].usage
    second = run(collect(backend.send("q", allow)))[-1].usage
    assert (first.input_tokens, first.cache_write_tokens) == (100, 3000)
    assert (second.input_tokens, second.output_tokens, second.cache_read_tokens, second.cache_write_tokens) == \
        (4, 15, 3000, 400)
    assert second.cost_usd == pytest.approx(0.01)
