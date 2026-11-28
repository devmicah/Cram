"""Persistent memory in SQLite: notes, quiz history, weak topics, sessions, Canvas cache.

One file (config `db_path`, default cram.db). Each call opens its own
connection, so tools running in worker threads are safe.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1
HALF_LIFE_DAYS = 14.0   # older quiz answers count half as much every two weeks
REVIEW_AFTER_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY, course TEXT, topic TEXT, text TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS quiz_results (
    id INTEGER PRIMARY KEY, course TEXT NOT NULL, topic TEXT NOT NULL, topic_label TEXT NOT NULL,
    correct INTEGER NOT NULL, question TEXT, answer TEXT, note TEXT, session_id INTEGER, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS quiz_course_topic ON quiz_results(course, topic);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS canvas_cache (
    key TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def norm_topic(topic: str) -> str:
    """Normalize a topic name so 'Eigenvalues ' and 'eigenvalue' are the same topic."""
    t = re.sub(r"\s+", " ", topic.strip().lower())
    t = re.sub(r"[^\w\s\-/&]", "", t)
    words = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w
             for w in t.split()]
    return " ".join(words)


class Memory:
    """All persistent state. Methods return plain dicts for easy JSON."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(SCHEMA)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # -- notes -------------------------------------------------------------

    def add_note(self, text: str, course: str | None = None, topic: str | None = None) -> int:
        with self._db() as db:
            cur = db.execute("INSERT INTO notes(course, topic, text, created_at) VALUES (?,?,?,?)",
                             (course, topic, text.strip(), utcnow().isoformat()))
            return int(cur.lastrowid)

    def notes(self, course: str | None = None, query: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql, args = "SELECT id, course, topic, text, created_at FROM notes WHERE 1=1", []
        if course:
            sql += " AND course = ?"
            args.append(course)
        if query:
            sql += " AND (text LIKE ? OR topic LIKE ?)"
            args += [f"%{query}%", f"%{query}%"]
        sql += " ORDER BY id DESC LIMIT ?"
        with self._db() as db:
            return [dict(r) for r in db.execute(sql, [*args, limit])]

    # -- quiz --------------------------------------------------------------

    def log_quiz(self, course: str, topic: str, correct: bool, question: str | None = None,
                 answer: str | None = None, note: str | None = None, session_id: int | None = None,
                 when: datetime | None = None) -> dict[str, Any]:
        """Record one answer; returns the topic's updated stats."""
        key = norm_topic(topic)
        if not key:
            raise ValueError("topic can't be empty")
        with self._db() as db:
            db.execute(
                "INSERT INTO quiz_results(course, topic, topic_label, correct, question, answer, note, session_id,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (course, key, topic.strip(), int(bool(correct)), question, answer, note, session_id,
                 (when or utcnow()).isoformat()))
        return next(s for s in self.topic_stats(course) if s["topic"] == key)

    def topics(self, course: str) -> list[str]:
        with self._db() as db:
            return [r[0] for r in db.execute(
                "SELECT topic FROM quiz_results WHERE course = ? GROUP BY topic ORDER BY MAX(id) DESC", (course,))]

    def topic_stats(self, course: str | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
        """Per-topic stats with a recency-weighted mastery estimate (0-1)."""
        now = now or utcnow()
        sql = "SELECT * FROM quiz_results" + (" WHERE course = ?" if course else "") + " ORDER BY id"
        with self._db() as db:
            rows = list(db.execute(sql, (course,) if course else ()))
        groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
        for r in rows:
            groups.setdefault((r["course"], r["topic"]), []).append(r)
        stats = []
        for (crs, topic), rs in groups.items():
            wc = wt = 0.0
            for r in rs:
                age = (now - datetime.fromisoformat(r["created_at"])).total_seconds() / 86400
                w = 0.5 ** (max(age, 0) / HALF_LIFE_DAYS)
                wc += w * r["correct"]
                wt += w
            mastery = (wc + 1) / (wt + 2)  # Laplace smoothing: one try isn't a verdict
            last = datetime.fromisoformat(rs[-1]["created_at"])
            wrong = [r["question"] for r in reversed(rs) if not r["correct"] and r["question"]][:3]
            stats.append({
                "course": crs, "topic": topic, "label": rs[-1]["topic_label"], "attempts": len(rs),
                "correct": sum(r["correct"] for r in rs), "accuracy": round(sum(r["correct"] for r in rs) / len(rs), 2),
                "mastery": round(mastery, 2), "last_result": "correct" if rs[-1]["correct"] else "wrong",
                "days_since": round((now - last).total_seconds() / 86400, 1), "recent_misses": wrong,
            })
        return stats

    def weak_topics(self, course: str | None = None, limit: int = 8, now: datetime | None = None
                    ) -> list[dict[str, Any]]:
        """Topics to review: low mastery, last answer wrong, or not practiced in a while."""
        out = []
        for s in self.topic_stats(course, now):
            missed = s["correct"] < s["attempts"]
            if s["last_result"] == "wrong" or (missed and s["mastery"] < 0.7):
                s["reason"] = "last answer wrong" if s["last_result"] == "wrong" else "low mastery"
            elif s["days_since"] >= REVIEW_AFTER_DAYS and s["mastery"] < 0.9:
                s["reason"] = "due for review"
            else:
                continue
            out.append(s)
        out.sort(key=lambda s: (s["reason"] == "due for review", s["mastery"]))
        return out[:limit]

    # -- sessions ----------------------------------------------------------

    def start_session(self, mode: str) -> int:
        with self._db() as db:
            cur = db.execute("INSERT INTO sessions(mode, started_at) VALUES (?, ?)", (mode, utcnow().isoformat()))
            return int(cur.lastrowid)

    def end_session(self, session_id: int, first_prompt: str = "") -> str:
        """Close a session with a short, model-free summary. Returns the summary."""
        with self._db() as db:
            mode = db.execute("SELECT mode FROM sessions WHERE id = ?", (session_id,)).fetchone()
            rows = list(db.execute("SELECT topic_label, correct FROM quiz_results WHERE session_id = ?",
                                   (session_id,)))
            summary = f"{mode[0] if mode else '?'}: {first_prompt.strip()[:100]}"
            if rows:
                missed = sorted({r["topic_label"] for r in rows if not r["correct"]})
                summary += f" | quiz {sum(r['correct'] for r in rows)}/{len(rows)} correct"
                if missed:
                    summary += f"; missed: {', '.join(missed[:5])}"
            db.execute("UPDATE sessions SET ended_at = ?, summary = ? WHERE id = ?",
                       (utcnow().isoformat(), summary, session_id))
        return summary

    def recent_sessions(self, limit: int = 5) -> list[dict[str, Any]]:
        with self._db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id, mode, started_at, summary FROM sessions WHERE summary IS NOT NULL "
                "ORDER BY id DESC LIMIT ?", (limit,))]

    # -- Canvas cache ------------------------------------------------------

    def cache_put(self, key: str, data: Any) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO canvas_cache(key, data, updated_at) VALUES (?,?,?)",
                       (key, json.dumps(data), utcnow().isoformat()))

    def cache_get(self, key: str) -> tuple[Any, str] | None:
        """(data, updated_at) or None."""
        with self._db() as db:
            row = db.execute("SELECT data, updated_at FROM canvas_cache WHERE key = ?", (key,)).fetchone()
        return (json.loads(row["data"]), row["updated_at"]) if row else None


_override: Memory | None = None


def set_memory(mem: Memory | None) -> None:
    """Swap the memory store (tests/evals)."""
    global _override
    _override = mem


def get_memory() -> Memory:
    if _override is not None:
        return _override
    return _default_memory()


@cache
def _default_memory() -> Memory:
    from agent.config import get_config

    return Memory(get_config().db_path)
