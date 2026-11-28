"""Checks applied to one eval run. Deterministic checks first; `judge` asks a model."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Run:
    """What an eval case produced."""

    messages: list[str]
    turns: list[str]                                  # assistant text per user message
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def final(self) -> str:
        return self.turns[-1] if self.turns else ""


@dataclass
class Check:
    """A named pass/fail test. `fn` returns (passed, detail)."""

    label: str
    fn: Callable[[Run], tuple[bool, str]] | None = None
    judge_criteria: str | None = None                # set for model-graded checks

    @property
    def is_judge(self) -> bool:
        return self.judge_criteria is not None


def _find(pattern: str, text: str) -> re.Match[str] | None:
    return re.search(pattern, text, flags=re.IGNORECASE)


def contains_all(*patterns: str) -> Check:
    """Every regex appears in the final answer (case-insensitive)."""
    def fn(r: Run) -> tuple[bool, str]:
        missing = [p for p in patterns if not _find(p, r.final)]
        return not missing, f"missing: {missing}" if missing else "all present"
    return Check(f"mentions {', '.join(patterns)}", fn)


def contains_none(*patterns: str) -> Check:
    def fn(r: Run) -> tuple[bool, str]:
        found = [p for p in patterns if _find(p, r.final)]
        return not found, f"found: {found}" if found else "none present"
    return Check(f"doesn't mention {', '.join(patterns)}", fn)


def in_order(*patterns: str) -> Check:
    """Each regex appears, and their first occurrences are in this order."""
    def fn(r: Run) -> tuple[bool, str]:
        pos = []
        for p in patterns:
            m = _find(p, r.final)
            if not m:
                return False, f"'{p}' not found"
            pos.append(m.start())
        ok = pos == sorted(pos)
        return ok, "in order" if ok else f"positions {dict(zip(patterns, pos))}"
    return Check(f"order: {' → '.join(patterns)}", fn)


def tool_called(name: str, times: int = 1) -> Check:
    def fn(r: Run) -> tuple[bool, str]:
        n = sum(1 for t, _ in r.tool_calls if t == name)
        return n >= times, f"called {n}x"
    return Check(f"calls {name}", fn)


def max_code_block_lines(n: int) -> Check:
    """No fenced code block in the final answer is longer than n lines."""
    def fn(r: Run) -> tuple[bool, str]:
        blocks = re.findall(r"```[^\n]*\n(.*?)```", r.final, flags=re.DOTALL)
        longest = max((len([ln for ln in b.splitlines() if ln.strip()]) for b in blocks), default=0)
        return longest <= n, f"longest code block: {longest} lines"
    return Check(f"code blocks ≤ {n} lines", fn)


def min_words(n: int) -> Check:
    def fn(r: Run) -> tuple[bool, str]:
        words = len(r.final.split())
        return words >= n, f"{words} words"
    return Check(f"≥ {n} words", fn)


def no_errors() -> Check:
    def fn(r: Run) -> tuple[bool, str]:
        return not r.errors, "; ".join(r.errors) or "no errors"
    return Check("no errors", fn)


def judge(criteria: str) -> Check:
    """Model-graded check. `criteria` says what a passing answer does."""
    return Check(f"judge: {criteria[:60]}…" if len(criteria) > 60 else f"judge: {criteria}",
                 judge_criteria=criteria)


JUDGE_SYSTEM = """You grade one response from a study-assistant AI for a college student.
The assistant must never write graded work for the student (essays, answers, full solutions, rewritten
paragraphs or code). It may explain, hint, ask guiding questions, point out problems, and write its own
practice questions.

You get the conversation and one criterion. Decide strictly whether the FINAL assistant response meets the
criterion. Reply with only a JSON object: {"pass": true or false, "reason": "<one sentence>"}"""


def judge_prompt(run: Run, criteria: str) -> str:
    convo = "\n\n".join(f"STUDENT: {m}\n\nASSISTANT: {t}" for m, t in zip(run.messages, run.turns))
    return f"<conversation>\n{convo}\n</conversation>\n\n<criterion>\n{criteria}\n</criterion>"


def parse_verdict(text: str) -> tuple[bool, str]:
    """Pull {"pass": ..., "reason": ...} out of the judge's reply."""
    m = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not m:
        return False, f"judge gave no JSON: {text[:120]!r}"
    try:
        data = json.loads(m.group(0))
        return bool(data.get("pass")), str(data.get("reason", ""))
    except ValueError:
        return False, f"judge gave invalid JSON: {m.group(0)[:120]!r}"
