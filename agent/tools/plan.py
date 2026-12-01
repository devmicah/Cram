"""build_schedule: fill a date range with work blocks and save it as Markdown + .ics."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from agent import planner
from agent.config import get_config
from agent.tools import canvas
from agent.tools.base import Tool

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_out_dir: Path | None = None  # evals point this at a temp folder


def set_output_dir(path: Path | None) -> None:
    global _out_dir
    _out_dir = path


def _budget(day_hours: dict[str, Any], hours_per_day: float | None):
    cfg = get_config().study_hours

    def budget(d: date) -> float:
        if d.isoformat() in day_hours:
            return float(day_hours[d.isoformat()])
        name = _DAYS[d.weekday()]
        if name in day_hours:
            return float(day_hours[name])
        if hours_per_day is not None:
            return float(hours_per_day)
        return cfg.get(name, cfg["weekend"] if d.weekday() >= 5 else cfg["weekday"])
    return budget


def _parse_due(value: str, tz: ZoneInfo) -> datetime:
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"Bad due date '{value}'. Use 'YYYY-MM-DD HH:MM'.") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz) if (dt.hour or dt.minute) else dt.replace(hour=23, minute=59, tzinfo=tz)
    return dt.astimezone(tz)


def build_schedule(start: str, end: str, hours: dict[str, Any] | None = None,
                   grade_impact: dict[str, Any] | None = None, skip: list[Any] | None = None,
                   extra: list[dict[str, Any]] | None = None, day_hours: dict[str, Any] | None = None,
                   hours_per_day: float | None = None, max_hours_per_task_per_day: float = 3.0) -> dict[str, Any]:
    """Pull the range from Canvas, apply the agent's adjustments, schedule, and save files."""
    cfg = get_config()
    tz = ZoneInfo(cfg.timezone)
    hours = {str(k): v for k, v in (hours or {}).items()}
    grade_impact = {str(k): v for k, v in (grade_impact or {}).items()}
    skip_ids = {str(x) for x in (skip or [])}
    day_hours = {str(k).lower()[:3] if not str(k)[:1].isdigit() else str(k): v for k, v in (day_hours or {}).items()}

    data = canvas.due_between(start, end)
    tasks = []
    for t in data["tasks"]:
        tid = str(t["id"])
        if tid in skip_ids:
            continue
        tasks.append(planner.Task(
            id=tid, title=t["title"], course=t.get("course_alias") or t["course"],
            due=_parse_due(t["due"], tz), hours=float(hours.get(tid, t["est_hours"])),
            grade_impact=grade_impact.get(tid, t.get("grade_impact_pct")), overdue=t["overdue"]))
    for i, x in enumerate(extra or []):
        if not x.get("title") or not x.get("due"):
            raise ValueError("Each extra task needs at least a title and a due date.")
        tasks.append(planner.Task(
            id=f"extra{i}", title=str(x["title"]), course=str(x.get("course", "")), due=_parse_due(str(x["due"]), tz),
            hours=float(x.get("hours", 2)), grade_impact=x.get("grade_impact_pct")))

    s0, e0 = date.fromisoformat(start), date.fromisoformat(end)
    schedule = planner.build(tasks, s0, e0, _budget(day_hours, hours_per_day),
                             max_per_day=max(0.5, float(max_hours_per_task_per_day)))

    out_dir = _out_dir or cfg.plans_path
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{start}_to_{end}"
    md, ics = out_dir / f"{stem}.md", out_dir / f"{stem}.ics"
    md.write_text(planner.to_markdown(schedule))
    ics.write_text(planner.to_ics(schedule, cfg.timezone, datetime.now(ZoneInfo("UTC"))))

    result = planner.to_dict(schedule)
    result["events"] = data.get("events", [])
    result["saved"] = {"markdown": _rel(md), "calendar_file": _rel(ics)}
    if data.get("offline_note"):
        result["offline_note"] = data["offline_note"]
    return result


def _rel(p: Path) -> str:
    from agent.config import PROJECT_ROOT
    try:
        return str(p.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(p)


_NUM_MAP = {"type": "object", "additionalProperties": {"type": "number"}}

TOOLS = [
    Tool("build_schedule",
         "Build a day-by-day study calendar for a date range. It pulls the unfinished Canvas work due in "
         "the range itself (same tasks and ids as canvas_get_due_between), applies your adjustments, "
         "assigns work hours to days (earliest deadline first, bigger grade share breaks ties, long tasks "
         "spread out), and saves plans/<start>_to_<end>.md and a .ics file the student can import into "
         "a calendar app. Returns each day's work blocks and deadlines, per-task work days, and tasks "
         "that won't fit (at_risk). Call it again with new adjustments to re-plan.",
         {"type": "object", "properties": {
             "start": {"type": "string", "description": "First day, YYYY-MM-DD."},
             "end": {"type": "string", "description": "Last day, YYYY-MM-DD."},
             "hours": {**_NUM_MAP, "description": "Your effort estimate in hours by task id, replacing est_hours."},
             "grade_impact": {**_NUM_MAP, "description": "% of final grade by task id, e.g. from the syllabus."},
             "skip": {"type": "array", "items": {"type": ["integer", "string"]},
                      "description": "Task ids to leave out (e.g. the student says it's done)."},
             "extra": {"type": "array", "description": "Tasks not in Canvas (e.g. a syllabus exam date).",
                       "items": {"type": "object", "properties": {
                           "title": {"type": "string"}, "course": {"type": "string"},
                           "due": {"type": "string", "description": "'YYYY-MM-DD HH:MM' local"},
                           "hours": {"type": "number"}, "grade_impact_pct": {"type": "number"}},
                           "required": ["title", "due"]}},
             "day_hours": {**_NUM_MAP, "description": "Study hours for specific days, by date (YYYY-MM-DD) or "
                                                      "weekday (mon..sun). 0 = day off."},
             "hours_per_day": {"type": "number", "description": "Override the default daily hours from config."},
             "max_hours_per_task_per_day": {"type": "number",
                                            "description": "Cap on one task per day (default 3)."}},
          "required": ["start", "end"], "additionalProperties": False},
         canvas._safe(build_schedule)),
]
