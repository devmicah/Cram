"""Offline tests for the agent loop using a scripted fake client."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest

from agent.config import Config, Price, load_config
from agent.loop import STEP_LIMIT_NOTE, Agent
from agent.modes import Mode
from agent.prompt_builder import build_system_prompt
from agent.tools.base import ToolInputError, validate_input

ROOT = Path(__file__).resolve().parent.parent
PRICE = {"test-model": Price(input=4.0, output=20.0, cache_read=0.2, cache_write=5.0)}


def text(t: str) -> NS:
    return NS(type="text", text=t)


def tool_use(name: str, args: dict[str, Any], id_: str = "tu_1") -> NS:
    return NS(type="tool_use", id=id_, name=name, input=args)


def response(content: list[NS], stop: str, model: str = "test-model") -> NS:
    usage = NS(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return NS(content=content, stop_reason=stop, model=model, usage=usage)


class FakeClient:
    """Mimics client.beta.messages.create, returning scripted responses and recording calls."""

    def __init__(self, responses: list[NS]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kwargs: Any) -> NS:
        self.calls.append(copy.deepcopy(kwargs))
        return self.responses.pop(0)


def make_agent(responses: list[NS], max_steps: int = 15) -> tuple[Agent, FakeClient]:
    client = FakeClient(responses)
    config = Config(model="test-model", max_steps=max_steps, prompts_dir=ROOT / "prompts", pricing=PRICE)
    return Agent(config, Mode("chat", ("get_current_time",)), client=client), client


def test_final_answer_without_tools() -> None:
    agent, client = make_agent([response([text("Hi!")], "end_turn")])
    result = agent.run("hello")
    assert result.text == "Hi!"
    assert result.stop_reason == "final"
    assert result.steps == 1
    req = client.calls[0]
    assert req["output_config"] == {"effort": "medium"}
    assert req["fallbacks"] == "default"
    assert "temperature" not in req


def test_tool_call_then_answer() -> None:
    agent, client = make_agent([
        response([text("Checking."), tool_use("get_current_time", {})], "tool_use"),
        response([text("It's Friday.")], "end_turn"),
    ])
    result = agent.run("what day is it?")
    assert result.text == "It's Friday."
    assert result.steps == 2
    tool_msg = client.calls[1]["messages"][-1]
    assert tool_msg["role"] == "user"
    assert tool_msg["content"][0]["type"] == "tool_result"
    assert "is_error" not in tool_msg["content"][0]


def test_bad_tool_args_return_error_result() -> None:
    agent, client = make_agent([
        response([tool_use("get_current_time", {"timezone": 5})], "tool_use"),
        response([text("ok")], "end_turn"),
    ])
    agent.run("time?")
    result_block = client.calls[1]["messages"][-1]["content"][0]
    assert result_block["is_error"] is True
    assert "must be of type string" in result_block["content"]


def test_unknown_tool_is_error_not_crash() -> None:
    agent, client = make_agent([
        response([tool_use("delete_canvas", {})], "tool_use"),
        response([text("ok")], "end_turn"),
    ])
    agent.run("x")
    assert client.calls[1]["messages"][-1]["content"][0]["is_error"] is True


def test_step_limit_forces_wrap_up_without_tools() -> None:
    looping = [response([tool_use("get_current_time", {}, f"tu_{i}")], "tool_use") for i in range(3)]
    agent, client = make_agent(looping + [response([text("Summary.")], "end_turn")], max_steps=3)
    result = agent.run("loop forever")
    assert result.stop_reason == "max_steps"
    assert result.text == "Summary."
    final_req = client.calls[-1]
    assert final_req["tool_choice"] == {"type": "none"}
    assert final_req["messages"][-1]["content"][-1] == {"type": "text", "text": STEP_LIMIT_NOTE}
    assert len(client.calls) == 4


def test_max_tokens_with_dangling_tool_use_keeps_history_valid() -> None:
    agent, _ = make_agent([response([tool_use("get_current_time", {})], "max_tokens")])
    result = agent.run("x")
    assert result.stop_reason == "max_tokens"
    last = agent.messages[-1]
    assert last["role"] == "user" and last["content"][0]["tool_use_id"] == "tu_1"


def test_refusal_reported() -> None:
    agent, _ = make_agent([response([], "refusal")])
    result = agent.run("x")
    assert result.stop_reason == "refusal"
    assert "declined" in result.text


def test_cost_tracking() -> None:
    agent, _ = make_agent([response([text("a")], "end_turn"), response([text("b")], "end_turn")])
    agent.run("1")
    agent.run("2")
    s = agent.tracker.session
    assert s.calls == 2 and s.input_tokens == 2000
    assert s.cost_usd == pytest.approx(2 * (1000 * 4 + 100 * 20) / 1e6)


def test_unpriced_model_flagged() -> None:
    agent, _ = make_agent([response([text("a")], "end_turn", model="mystery-model")])
    agent.run("1")
    assert agent.tracker.session.unpriced_calls == 1


def test_api_error_on_first_call_rolls_back_history() -> None:
    agent, client = make_agent([])
    client.beta.messages.create = lambda **_: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        agent.run("hello")
    assert agent.messages == []


def test_system_prompt_starts_with_integrity_rules() -> None:
    prompt = build_system_prompt("chat", ROOT / "prompts")
    assert prompt.startswith("# Academic integrity")
    assert "Mode: chat" in prompt


def test_validate_input() -> None:
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"],
              "additionalProperties": False}
    validate_input(schema, {"n": 3})
    for bad in ({}, {"n": "3"}, {"n": True}, {"n": 1, "x": 2}):
        with pytest.raises(ToolInputError):
            validate_input(schema, bad)


def test_repo_config_loads() -> None:
    config = load_config(ROOT / "config.yaml")
    assert config.model == "claude-opus-5-5"
    assert config.effort == "medium"
    assert config.model in config.pricing


def test_local_config_overrides_shared(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("model: claude-opus-5-5\ntimezone: UTC\ncourse_aliases: {}\n")
    (tmp_path / "config.local.yaml").write_text("timezone: America/Denver\ncourse_aliases:\n  bio: Biology\n")
    config = load_config(tmp_path / "config.yaml")
    assert config.timezone == "America/Denver" and config.course_aliases == {"bio": "Biology"}
    assert config.model == "claude-opus-5-5"


def test_shared_config_has_no_personal_aliases() -> None:
    import yaml

    assert yaml.safe_load((ROOT / "config.yaml").read_text())["course_aliases"] == {}
