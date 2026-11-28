"""SQLite memory, weak-topic scoring, memory tools, sessions, and /weak (offline)."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from rich.console import Console

from agent.config import Config
from agent.events import TextDelta, ToolCall, TurnDone
from agent.memory import Memory, norm_topic, utcnow
from agent.modes import get_mode
from agent.tools import memory_tools as mt
from agent.tools.registry import all_tools
from cli.repl import Repl
from tests.test_backends import CONFIG, ScriptedBackend


@pytest.fixture(autouse=True)
def aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(model="m", course_aliases={"linalg": "Linear Algebra", "dm": "Data Mining"})
    monkeypatch.setattr(mt, "get_config", lambda: cfg)


def test_norm_topic() -> None:
    assert norm_topic("  Eigenvalues ") == norm_topic("eigenvalue") == "eigenvalue"
    assert norm_topic("Gini index!") == "gini index"
    assert norm_topic("basis") == "basis"


def test_weak_topics_ranked_by_mastery(temp_memory: Memory) -> None:
    for ok in (False, False, True):
        temp_memory.log_quiz("linalg", "Eigenvectors", ok)
    for ok in (True, True, True, True):
        temp_memory.log_quiz("linalg", "Determinants", ok)
    temp_memory.log_quiz("linalg", "Diagonalization", False, question="Is [[3,1],[0,3]] diagonalizable?")
    weak = temp_memory.weak_topics("linalg")
    assert [w["topic"] for w in weak] == ["diagonalization", "eigenvector"]
    assert weak[0]["recent_misses"] == ["Is [[3,1],[0,3]] diagonalizable?"]
    assert weak[0]["reason"] == "last answer wrong"


def test_recency_weighting_and_review_due(temp_memory: Memory) -> None:
    old = utcnow() - timedelta(days=60)
    for _ in range(4):
        temp_memory.log_quiz("dm", "entropy", False, when=old)       # old misses...
    for _ in range(3):
        temp_memory.log_quiz("dm", "entropy", True)                  # ...recent wins dominate
    stats = {s["topic"]: s for s in temp_memory.topic_stats("dm")}
    assert stats["entropy"]["accuracy"] == pytest.approx(3 / 7, abs=0.01)
    assert stats["entropy"]["mastery"] > 0.75
    temp_memory.log_quiz("dm", "bagging", True, when=utcnow() - timedelta(days=10))
    temp_memory.log_quiz("dm", "bagging", True, when=utcnow() - timedelta(days=10))
    reasons = {w["topic"]: w["reason"] for w in temp_memory.weak_topics("dm")}
    assert reasons == {"bagging": "due for review"}


def test_notes_and_search(temp_memory: Memory) -> None:
    temp_memory.add_note("Mixes up AM and GM", course="linalg", topic="multiplicity")
    temp_memory.add_note("Exam covers trees", course="dm")
    assert [n["text"] for n in temp_memory.notes("linalg")] == ["Mixes up AM and GM"]
    assert [n["course"] for n in temp_memory.notes(query="exam")] == ["dm"]


def test_sessions_get_quiz_summary(temp_memory: Memory) -> None:
    sid = temp_memory.start_session("quiz")
    temp_memory.log_quiz("linalg", "eigenvalue", True, session_id=sid)
    temp_memory.log_quiz("linalg", "basis", False, session_id=sid)
    summary = temp_memory.end_session(sid, "Quiz me on: linalg eigenvalues")
    assert summary == "quiz: Quiz me on: linalg eigenvalues | quiz 1/2 correct; missed: basis"
    assert temp_memory.recent_sessions()[0]["summary"] == summary


def test_tools_normalize_course_names(temp_memory: Memory) -> None:
    tools = all_tools()
    tools["log_quiz_result"].run({"topic": "Eigenvalues", "correct": False, "course": "Linear Algebra"})
    out = mt.log_quiz_result("eigenvalue", True, "MATH 2400 - Linear Algebra")
    assert out["topic_stats"]["attempts"] == 2 and out["known_topics"] == ["eigenvalue"]
    assert temp_memory.topics("linalg") == ["eigenvalue"]
    weak = mt.get_weak_topics("linalg")
    assert weak["known_topics"] == ["eigenvalue"]
    mt.save_note("Remember the identity matrix trick", course="linalg")
    assert mt.get_notes("Linear Algebra")["notes"][0]["course"] == "linalg"
    with pytest.raises(Exception):
        tools["log_quiz_result"].run({"topic": "x", "correct": "yes", "course": "dm"})


def test_repl_records_session_and_shows_weak(temp_memory: Memory) -> None:
    console = Console(record=True, width=100)
    repl = Repl(CONFIG, mode="quiz", backend="api", console=console)
    backend = ScriptedBackend([ToolCall("1", "log_quiz_result", {}), TextDelta("Next question…"),
                               TurnDone("final", 2)])
    backend.mode = get_mode("quiz")
    repl.backend = backend

    def fake_log() -> None:  # what the tool would do mid-turn
        mt.log_quiz_result("basis", False, "linalg", question="What is a basis?")

    async def go() -> None:
        await repl.handle("Quiz me on: linalg")
        fake_log()
        repl.show_weak("linalg")
        await repl.switch_mode("chat")   # ends the quiz session

    asyncio.run(go())
    out = console.export_text()
    assert "basis" in out and "last answer wrong" in out
    summary = temp_memory.recent_sessions()[0]["summary"]
    assert summary.startswith("quiz: Quiz me on: linalg") and "missed: basis" in summary


def test_never_missed_topic_is_not_low_mastery(temp_memory: Memory) -> None:
    temp_memory.log_quiz("dm", "pruning", True)
    assert temp_memory.weak_topics("dm") == []
