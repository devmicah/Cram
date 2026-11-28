"""Memory tools: notes, quiz logging, weak topics. Backed by agent/memory.py."""

from __future__ import annotations

from typing import Any

from agent.config import get_config
from agent.memory import get_memory
from agent.tools.base import Tool

_session_id: int | None = None


def set_session(session_id: int | None) -> None:
    """The UI tells tools which session is running (so quiz results group by session)."""
    global _session_id
    _session_id = session_id


def normalize_course(course: str | None) -> str | None:
    """Map 'Linear Algebra', 'MATH 2400', or 'linalg' to the alias 'linalg' when one exists."""
    if not course:
        return None
    key = course.strip().lower()
    aliases = get_config().course_aliases
    if key in aliases:
        return key
    for alias, target in aliases.items():
        if target.lower() in key or key in target.lower():
            return alias
    return key


def save_note(text: str, course: str | None = None, topic: str | None = None) -> dict[str, Any]:
    """Store a note for later sessions."""
    note_id = get_memory().add_note(text, normalize_course(course), topic)
    return {"saved": True, "id": note_id}


def get_notes(course: str | None = None, query: str | None = None, limit: int = 10) -> dict[str, Any]:
    """Saved notes (newest first) plus summaries of recent sessions."""
    mem = get_memory()
    return {"notes": mem.notes(normalize_course(course), query, max(1, min(int(limit), 50))),
            "recent_sessions": mem.recent_sessions(5)}


def log_quiz_result(topic: str, correct: bool, course: str, question: str | None = None,
                    student_answer: str | None = None, note: str | None = None) -> dict[str, Any]:
    """Record one quiz answer and return the topic's updated stats."""
    crs = normalize_course(course) or "general"
    stats = get_memory().log_quiz(crs, topic, correct, question, student_answer, note, _session_id)
    return {"logged": True, "topic_stats": {k: stats[k] for k in ("topic", "attempts", "accuracy", "mastery")},
            "known_topics": get_memory().topics(crs)[:20]}


def get_weak_topics(course: str | None = None, limit: int = 8) -> dict[str, Any]:
    """Topics the student should review, with recent misses, plus all topic names used so far."""
    crs = normalize_course(course)
    mem = get_memory()
    weak = mem.weak_topics(crs, max(1, min(int(limit), 20)))
    keep = ("course", "label", "attempts", "accuracy", "mastery", "days_since", "reason", "recent_misses")
    return {"weak_topics": [{k: w[k] for k in keep} for w in weak],
            "known_topics": mem.topics(crs) if crs else [],
            "note": None if weak else "No weak topics yet (or no quiz history for this course)."}


_COURSE = {"type": "string", "description": "Course alias (e.g. 'linalg') or name."}

TOOLS = [
    Tool("save_note",
         "Save a short note that persists across sessions (e.g. 'confuses AM vs GM', 'exam covers ch 4-6').",
         {"type": "object", "properties": {
             "text": {"type": "string"}, "course": _COURSE,
             "topic": {"type": "string", "description": "Optional topic tag."}},
          "required": ["text"], "additionalProperties": False},
         save_note),
    Tool("get_notes",
         "Get saved notes (optionally filtered by course or a search word) and short summaries of recent sessions.",
         {"type": "object", "properties": {
             "course": _COURSE, "query": {"type": "string"},
             "limit": {"type": "integer", "description": "Max notes (default 10)."}},
          "required": [], "additionalProperties": False},
         get_notes),
    Tool("log_quiz_result",
         "Record whether the student answered one quiz question correctly. Call once per graded answer. "
         "Reuse an existing topic name from known_topics when it fits, so history stays grouped. Partial "
         "credit counts as correct=false with a note.",
         {"type": "object", "properties": {
             "topic": {"type": "string", "description": "Short topic name, e.g. 'eigenvector computation'."},
             "correct": {"type": "boolean"}, "course": _COURSE,
             "question": {"type": "string", "description": "The question asked (short)."},
             "student_answer": {"type": "string", "description": "What the student said (short)."},
             "note": {"type": "string", "description": "What they got wrong or partially right."}},
          "required": ["topic", "correct", "course"], "additionalProperties": False},
         log_quiz_result),
    Tool("get_weak_topics",
         "Topics to review for a course, based on quiz history (recent answers weigh more): low mastery, "
         "last answer wrong, or not practiced in a week. Includes recently missed questions.",
         {"type": "object", "properties": {
             "course": _COURSE, "limit": {"type": "integer", "description": "Max topics (default 8)."}},
          "required": [], "additionalProperties": False},
         get_weak_topics),
]
