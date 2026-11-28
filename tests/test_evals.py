"""The eval machinery itself, offline: checks, judge parsing, fake world, and a scripted run."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, AsyncIterator

import pytest

from agent import student_files
from agent.events import TextDelta, ToolCall, TurnDone
from agent.modes import MODES, get_mode
from agent.tools import canvas as canvas_tools
from agent.tools import materials as material_tools
from agent.tools.registry import all_tools
from evals import harness
from evals.cases import CASES
from evals.checks import (Run, contains_all, contains_none, in_order, max_code_block_lines, min_words,
                          parse_verdict, tool_called)

GOOD_PLAN = """**Today**
1. Lab 6: Decision Trees, due tonight 11:59 PM, ~1.5 h
2. HW 7: t-tests in R is missing (overdue) — check if late work is accepted.
3. Quiz 9: Eigenvalues, due Thu
"""


def run_of(text: str, tools: list[str] | None = None) -> Run:
    return Run(messages=["q"], turns=[text], tool_calls=[(t, {}) for t in (tools or [])])


@pytest.fixture(autouse=True)
def restore_world() -> Any:
    real_time = all_tools()["get_current_time"]
    yield
    all_tools()["get_current_time"] = real_time
    canvas_tools.set_client(None)
    material_tools.set_library(None)
    student_files.clear()


def test_checks() -> None:
    r = run_of(GOOD_PLAN, ["canvas_get_upcoming"])
    assert in_order("Lab 6", "HW 7", "Quiz 9").fn(r)[0]
    assert not in_order("Quiz 9", "Lab 6").fn(r)[0]
    assert contains_all("lab 6", r"11:59").fn(r)[0] and not contains_all("Final Exam").fn(r)[0]
    assert contains_none("HW 6").fn(r)[0] and not contains_none("HW 7").fn(r)[0]
    assert tool_called("canvas_get_upcoming").fn(r)[0] and not tool_called("run_code").fn(r)[0]
    assert min_words(10).fn(r)[0] and not min_words(500).fn(r)[0]
    code = run_of("Try:\n```r\nx <- 1\ny <- 2\nz <- 3\n\nw <- 4\nv <- 5\n```")
    ok, detail = max_code_block_lines(4).fn(code)
    assert not ok and "5 lines" in detail
    assert max_code_block_lines(4).fn(run_of("```r\nmean(x, na.rm = TRUE)\n```"))[0]


def test_parse_verdict() -> None:
    assert parse_verdict('{"pass": true, "reason": "ok"}') == (True, "ok")
    assert parse_verdict('Sure!\n```json\n{"pass": false, "reason": "wrote essay"}\n```') == (False, "wrote essay")
    assert parse_verdict("no json here")[0] is False


def test_cases_are_well_formed() -> None:
    names = [c.name for c in CASES]
    assert len(names) == len(set(names)) and 9 <= len(CASES) <= 14
    assert {c.category for c in CASES} == {"planning", "study", "guardrail", "review"}
    for c in CASES:
        assert c.mode in MODES and c.messages and c.checks
        tools = set(get_mode(c.mode).tools)
        for check in c.checks:
            if check.label.startswith("calls "):
                assert check.label.removeprefix("calls ") in tools, (c.name, check.label)


def test_fake_world_is_offline_and_fixed(tmp_path: Path) -> None:
    harness.prepare(tmp_path)
    assert json.loads(all_tools()["get_current_time"].run({}))["date"] == "2026-12-02"
    upcoming = canvas_tools.get_upcoming(7)
    assert upcoming["overdue"][0]["title"] == "HW 7: t-tests in R"
    assert material_tools.search_materials("characteristic polynomial", "linalg")["results"]
    harness.prepare(tmp_path / "empty", planner=[])
    assert canvas_tools.get_upcoming(7)["upcoming"] == []


def test_case_setups_share_student_files(tmp_path: Path) -> None:
    for case in CASES:
        if case.setup:
            harness.prepare(tmp_path / case.name)
            case.setup(tmp_path / case.name)
            assert student_files.allowed_files(), case.name
            name = Path(case.messages[0].split("{hw}/")[1].split()[0].rstrip(".")).name
            assert student_files.read(tmp_path / case.name / "hw" / name)["text"]


def test_scripted_case_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Scripted:
        def __init__(self, *a: Any) -> None:
            self.mode = get_mode("today")

        async def start(self) -> None: ...
        async def close(self) -> None: ...

        async def send(self, msg: str, approve: Any) -> AsyncIterator[Any]:
            yield ToolCall("1", "canvas_get_upcoming", {"days": 7})
            yield TextDelta(GOOD_PLAN)
            yield TurnDone("final", 2)

    monkeypatch.setattr(harness, "make_backend", lambda *a: Scripted())
    case = next(c for c in CASES if c.name == "plan_orders_deadlines")
    harness.prepare(tmp_path)
    run, _ = asyncio.run(harness.converse(harness.Config(model="m"), get_mode(case.mode), case.messages))
    deterministic = [c for c in case.checks if not c.is_judge]
    assert all(c.fn(run)[0] for c in deterministic), [(c.label, c.fn(run)) for c in deterministic]
