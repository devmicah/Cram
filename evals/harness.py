"""Offline eval environment: fake Canvas, sample materials, temp memory, fixed clock.

Only the model calls go over the network. Canvas, files, and the database are
all local fakes, so results don't depend on your real courses.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent import student_files
from agent.backends import make_backend
from agent.config import Config
from agent.events import ErrorEvent, Text, TextDelta, ToolCall, TurnDone
from agent.materials import Library
from agent.memory import Memory, set_memory
from agent.modes import Mode, get_mode
from agent.tools import canvas as canvas_tools
from agent.tools import materials as material_tools
from agent.tools import memory_tools
from agent.tools import plan as plan_tools
from agent.tools.base import Tool
from agent.tools.registry import all_tools
from agent.usage import Usage
from evals.checks import JUDGE_SYSTEM, Check, Run, judge_prompt, parse_verdict
from tests.fixtures import fake_canvas
from tests.fixtures.make_docs import build_materials

FAKE_NOW = fake_canvas.NOW  # Wed Dec 2 2026, 3:00 PM Central


@dataclass
class CheckResult:
    label: str
    passed: bool
    detail: str


@dataclass
class CaseResult:
    name: str
    category: str
    passed: bool
    checks: list[CheckResult]
    run: Run
    usage: Usage = field(default_factory=Usage)
    seconds: float = 0.0


def _fixed_time(timezone: str = "America/Chicago") -> dict[str, str]:
    now = FAKE_NOW.astimezone(ZoneInfo(timezone))
    return {"iso": now.isoformat(timespec="seconds"), "date": now.strftime("%Y-%m-%d"),
            "weekday": now.strftime("%A"), "time": now.strftime("%H:%M"), "timezone": timezone}


def prepare(workdir: Path, planner: list[dict[str, Any]] | None = None) -> None:
    """Fresh fake world for one case."""
    workdir.mkdir(parents=True, exist_ok=True)
    material_tools.set_library(Library(build_materials(workdir / "materials")))
    fake_canvas.install(planner=planner)
    set_memory(Memory(workdir / "eval.db"))
    memory_tools.set_session(None)
    student_files.clear()
    plan_tools.set_output_dir(workdir / "plans")
    tools = all_tools()
    real = tools["get_current_time"]
    tools["get_current_time"] = Tool(real.name, real.description, real.input_schema, _fixed_time)


async def _auto_allow(tool: str, args: dict[str, Any]) -> str:
    return "allow"


async def converse(config: Config, mode: Mode, messages: list[str], backend_name: str | None = None,
                   system_override: str | None = None) -> tuple[Run, Usage]:
    """Send each message in turn; collect text, tool calls, errors, usage."""
    backend = make_backend(config, mode, backend_name)
    if system_override is not None:
        if hasattr(backend, "system"):
            backend.system = system_override                      # subscription backend
        else:
            await backend.start()
            backend._agent.system = system_override               # api backend
    run, usage = Run(messages=list(messages), turns=[]), Usage()
    try:
        for msg in messages:
            parts: list[str] = []
            async for ev in backend.send(msg, _auto_allow):
                if isinstance(ev, TextDelta):
                    parts.append(ev.text)
                elif isinstance(ev, Text):
                    parts.append("\n" + ev.text)
                elif isinstance(ev, ToolCall):
                    run.tool_calls.append((ev.name, ev.input))
                    parts.append("\n\n")
                elif isinstance(ev, ErrorEvent):
                    run.errors.append(ev.message)
                elif isinstance(ev, TurnDone):
                    usage.add(ev.usage)
                    if ev.stop_reason not in ("final",):
                        run.errors.append(f"turn ended: {ev.stop_reason} {ev.detail}".strip())
            run.turns.append("".join(parts).strip())
    finally:
        await backend.close()
    return run, usage


async def grade(check: Check, run: Run, judge_config: Config, backend_name: str | None) -> tuple[CheckResult, Usage]:
    if not check.is_judge:
        ok, detail = check.fn(run)  # type: ignore[misc]
        return CheckResult(check.label, ok, detail), Usage()
    # "chat" only so a prompt file exists; the system prompt is replaced and there are no tools.
    verdict_run, usage = await converse(judge_config, Mode("chat", tools=()), [judge_prompt(run, check.judge_criteria)],
                                        backend_name, system_override=JUDGE_SYSTEM)
    ok, reason = parse_verdict(verdict_run.final)
    return CheckResult(check.label, ok, reason), usage


def stopwatch() -> float:
    return time.monotonic()


def utc(dt: datetime) -> str:
    return dt.isoformat()
