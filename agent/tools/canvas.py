"""Read-only Canvas tools: courses, assignments, upcoming deadlines, rubrics.

Results are trimmed to the fields a planner needs, with due dates converted to
local time and a computed status, to keep token use low.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from agent.canvas import CanvasClient, CanvasError
from agent.config import get_config
from agent.memory import get_memory
from agent.tools.base import Tool

_client: CanvasClient | None = None
_stale_since: str | None = None  # set when a result came from the offline cache
_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)  # noqa: E731  (tests override)


def set_client(client: CanvasClient | None) -> None:
    """Swap the Canvas client (tests and evals use a mocked transport)."""
    global _client
    _client = client


def client() -> CanvasClient:
    global _client
    if _client is None:
        get_config()  # loads .env, where CANVAS_BASE_URL / CANVAS_TOKEN live
        _client = CanvasClient.from_env()
    return _client


# -- formatting helpers --------------------------------------------------------

def _tz() -> ZoneInfo:
    return ZoneInfo(get_config().timezone)


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def _fmt_local(dt: datetime) -> str:
    local = dt.astimezone(_tz())
    return local.strftime("%a %b %-d, %-I:%M %p")


def _due_in(due: datetime, now: datetime) -> str:
    secs = (due - now).total_seconds()
    hours = abs(secs) / 3600
    span = f"{round(hours)} hour{'s' if round(hours) != 1 else ''}" if hours < 36 else f"{round(hours / 24)} days"
    return f"overdue by {span}" if secs < 0 else f"in {span}"


def _text(html_str: str | None, limit: int = 4000) -> str:
    """Strip HTML to plain text."""
    if not html_str:
        return ""
    s = re.sub(r"<(br|/p|/li|/h\d)\s*/?>", "\n", html_str, flags=re.I)
    s = re.sub(r"<li[^>]*>", "- ", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"\n\s*\n+", "\n\n", s).strip()
    return s if len(s) <= limit else s[:limit] + " …[truncated]"


def _status(sub: dict[str, Any] | None, due: datetime | None, now: datetime, no_submission: bool = False) -> str:
    """One of: excused, graded, submitted, missing, overdue, not submitted, no online submission."""
    sub = sub or {}
    if sub.get("excused"):
        return "excused"
    if sub.get("graded") or sub.get("workflow_state") == "graded":
        return "graded"
    if sub.get("submitted") or sub.get("submitted_at") or sub.get("workflow_state") in ("submitted", "pending_review"):
        return "submitted"
    if sub.get("missing"):
        return "missing"
    if no_submission:
        return "no online submission"
    if due and due < now:
        return "overdue"
    return "not submitted"


DONE = {"excused", "graded", "submitted"}


# -- fetching with offline fallback ---------------------------------------------

def _fetch(key: str, path: str, params: dict[str, Any] | None = None) -> Any:
    """GET from Canvas and cache the result in memory; if Canvas is unreachable, use the cache."""
    global _stale_since
    try:
        data = client().get(path, params)
    except CanvasError as e:
        hit = get_memory().cache_get(key) if e.offline else None
        if hit is None:
            raise
        _stale_since = hit[1]
        return hit[0]
    get_memory().cache_put(key, data)
    return data


def _with_stale_note(result: dict[str, Any]) -> dict[str, Any]:
    global _stale_since
    if _stale_since:
        result["offline_note"] = f"Canvas is unreachable; this is cached data from {_stale_since[:16]} UTC."
        _stale_since = None
    return result


# -- course resolution ---------------------------------------------------------

def _courses() -> list[dict[str, Any]]:
    raw = _fetch("courses", "courses", {"enrollment_state": "active", "include[]": "term"})
    return [c for c in raw if c.get("name") and not c.get("access_restricted_by_date")]


def _alias_for(course: dict[str, Any]) -> str | None:
    for alias, target in get_config().course_aliases.items():
        if _matches(course, target):
            return alias
    return None


def _matches(course: dict[str, Any], needle: str) -> bool:
    n = needle.lower()
    return n in course.get("name", "").lower() or n in (course.get("course_code") or "").lower()


def resolve_course(course: str | int) -> dict[str, Any]:
    """Find a course by id, alias from config, or part of its name/code."""
    courses = _courses()
    key = str(course).strip()
    if key.isdigit():
        for c in courses:
            if str(c["id"]) == key:
                return c
    target = get_config().course_aliases.get(key, key)
    hits = [c for c in courses if _matches(c, target)]
    if len(hits) == 1:
        return hits[0]
    names = "; ".join(f"{c['name']} (id {c['id']})" for c in (hits or courses))
    if hits:
        raise ValueError(f"'{course}' matches more than one course: {names}. Use the id.")
    raise ValueError(f"No active course matches '{course}'. Your courses: {names}")


# -- tools -----------------------------------------------------------------------

def list_courses() -> dict[str, Any]:
    """Active courses with ids, codes, terms, and any alias from config."""
    return _with_stale_note({"courses": [
        {"id": c["id"], "name": c["name"], "code": c.get("course_code"),
         "term": (c.get("term") or {}).get("name"), "alias": _alias_for(c)}
        for c in _courses()
    ]})


def get_assignments(course: str, include_past: bool = False) -> dict[str, Any]:
    """Assignments for one course, sorted by due date, with status and grade-group weights."""
    c = resolve_course(course)
    now = _now()
    groups = {g["id"]: g for g in _fetch(f"groups:{c['id']}", f"courses/{c['id']}/assignment_groups")}
    weighted = bool(c.get("apply_assignment_group_weights"))
    raw = _fetch(f"assignments:{c['id']}", f"courses/{c['id']}/assignments",
                 {"include[]": "submission", "order_by": "due_at"})
    out = []
    for a in raw:
        due = _parse(a.get("due_at"))
        types = a.get("submission_types") or []
        status = _status(a.get("submission"), due, now, no_submission=types in (["none"], ["on_paper"]))
        if not include_past and due and due < now and status in DONE:
            continue
        g = groups.get(a.get("assignment_group_id"), {})
        group = g.get("name")
        if group and weighted and g.get("group_weight"):
            group += f" ({g['group_weight']:g}% of grade)"
        out.append({
            "id": a["id"], "name": a["name"],
            "due": _fmt_local(due) if due else None, "due_in": _due_in(due, now) if due else None,
            "points": a.get("points_possible"), "status": status, "group": group,
            "has_rubric": bool(a.get("rubric")), "_sort": due or datetime.max.replace(tzinfo=timezone.utc),
        })
    out.sort(key=lambda x: x.pop("_sort"))
    return _with_stale_note({"course": c["name"], "course_id": c["id"], "assignments": out})


def get_upcoming(days: int = 7) -> dict[str, Any]:
    """Everything due in the next `days` days across all courses, plus overdue work from the last 2 weeks."""
    days = max(1, min(int(days), 60))
    now = _now()
    items = _fetch(f"planner:{days}", "planner/items", {
        "start_date": (now - timedelta(days=14)).isoformat(),
        "end_date": (now + timedelta(days=days)).isoformat(),
    })
    overdue, upcoming = [], []
    for it in items:
        p = it.get("plannable") or {}
        kind = it.get("plannable_type", "")
        due = _parse(p.get("due_at") or p.get("todo_date") or it.get("plannable_date"))
        if due is None:
            continue
        subs = it.get("submissions") if isinstance(it.get("submissions"), dict) else None
        status = _status(subs, due, now, no_submission=subs is None and kind != "planner_note")
        if kind == "calendar_event":
            status = "event"
        if (it.get("planner_override") or {}).get("marked_complete"):
            status = "marked done"
        entry = {
            "title": p.get("title") or p.get("name"), "course": it.get("context_name"),
            "course_id": it.get("course_id"), "type": kind, "id": it.get("plannable_id"),
            "due": _fmt_local(due), "due_in": _due_in(due, now), "points": p.get("points_possible"),
            "status": status, "_sort": due,
        }
        if due < now:
            if status in ("missing", "overdue"):
                overdue.append(entry)
        else:
            upcoming.append(entry)
    for lst in (overdue, upcoming):
        lst.sort(key=lambda x: x["_sort"])
        for x in lst:
            x.pop("_sort")
    return _with_stale_note({"now": _fmt_local(now), "window_days": days, "overdue": overdue,
                             "upcoming": upcoming})


def get_rubric(course: str, assignment_id: int) -> dict[str, Any]:
    """An assignment's instructions and rubric criteria (if it has a rubric)."""
    c = resolve_course(course)
    a = client().get(f"courses/{c['id']}/assignments/{int(assignment_id)}", paginate=False)
    due = _parse(a.get("due_at"))
    rubric = [
        {"criterion": r.get("description"), "details": _text(r.get("long_description"), 800),
         "points": r.get("points"),
         "ratings": [{"label": x.get("description"), "points": x.get("points"),
                      "details": _text(x.get("long_description"), 400)} for x in r.get("ratings", [])]}
        for r in a.get("rubric") or []
    ]
    return {
        "assignment": a.get("name"), "course": c["name"], "points": a.get("points_possible"),
        "due": _fmt_local(due) if due else None, "instructions": _text(a.get("description")),
        "rubric": rubric or None,
        "note": None if rubric else "No rubric is attached; use the instructions as the criteria.",
    }


# -- date-range planning ----------------------------------------------------------

def _grade_impact(c: dict[str, Any], assignments: list[dict[str, Any]],
                  groups: dict[int, dict[str, Any]]) -> dict[int, float]:
    """Estimated % of the final grade each assignment is worth, from Canvas group weights.

    Weighted courses: group weight x (points / points in that group). Unweighted: points / all points.
    """
    counted = [a for a in assignments if (a.get("points_possible") or 0) > 0 and not a.get("omit_from_final_grade")]
    weighted = bool(c.get("apply_assignment_group_weights"))
    totals: dict[Any, float] = {}
    for a in counted:
        key = a.get("assignment_group_id") if weighted else "all"
        totals[key] = totals.get(key, 0.0) + a["points_possible"]
    out = {}
    for a in counted:
        key = a.get("assignment_group_id") if weighted else "all"
        share = a["points_possible"] / totals[key]
        weight = (groups.get(key) or {}).get("group_weight") if weighted else 100.0
        if weight:
            out[a["id"]] = round(share * weight, 2)
    return out


def _local_day_bounds(start: str, end: str) -> tuple[datetime, datetime]:
    try:
        s, e = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise ValueError("Dates must be YYYY-MM-DD, e.g. 2026-12-01.") from None
    if e < s:
        raise ValueError("The end date is before the start date.")
    if (e - s).days > 120:
        raise ValueError("That range is over 120 days. Pick a shorter one.")
    tz = _tz()
    return (datetime.combine(s, datetime.min.time(), tz),
            datetime.combine(e, datetime.max.time(), tz))


def due_between(start: str, end: str) -> dict[str, Any]:
    """Unfinished work due between two dates (inclusive) in every course, with grade impact.

    Also returns missing/overdue work from the 14 days before `start` (and before now), and
    calendar events (like exams) in the range for context.
    """
    lo, hi = _local_day_bounds(start, end)
    now = _now()
    since = min(lo, now) - timedelta(days=14)
    tasks, notes = [], []
    for c in _courses():
        try:
            groups = {g["id"]: g for g in _fetch(f"groups:{c['id']}", f"courses/{c['id']}/assignment_groups")}
            raw = _fetch(f"assignments:{c['id']}", f"courses/{c['id']}/assignments",
                         {"include[]": "submission", "order_by": "due_at"})
        except CanvasError as e:
            notes.append(f"{c['name']}: {e}")
            continue
        impact = _grade_impact(c, raw, groups)
        weighted = bool(c.get("apply_assignment_group_weights")) and any(g.get("group_weight") for g in groups.values())
        for a in raw:
            due = _parse(a.get("due_at"))
            if due is None or due > hi or due < since:
                continue
            types = a.get("submission_types") or []
            status = _status(a.get("submission"), due, now, no_submission=types in (["none"], ["on_paper"]))
            if status in DONE:
                continue
            late = due < max(lo, now)
            if late and status not in ("missing", "overdue"):
                continue
            g = groups.get(a.get("assignment_group_id"), {})
            tasks.append({
                "id": a["id"], "title": a["name"], "course": c["name"], "course_alias": _alias_for(c),
                "due": due.astimezone(_tz()).strftime("%Y-%m-%d %H:%M"), "due_label": _fmt_local(due),
                "points": a.get("points_possible"), "group": g.get("name"),
                "grade_impact_pct": impact.get(a["id"]),
                "grade_basis": "group weights" if weighted else "share of course points",
                "type": _kind(a), "status": status, "overdue": late,
                "est_hours": estimate_hours(a["name"], a.get("points_possible"), _kind(a)),
            })
    tasks.sort(key=lambda t: t["due"])
    events = []
    try:
        for it in _fetch(f"planner:{start}:{end}", "planner/items",
                         {"start_date": lo.isoformat(), "end_date": hi.isoformat()}):
            if it.get("plannable_type") == "calendar_event":
                when = _parse(it.get("plannable_date"))
                events.append({"title": (it.get("plannable") or {}).get("title"), "course": it.get("context_name"),
                               "when": _fmt_local(when) if when else None})
    except CanvasError:
        pass
    result: dict[str, Any] = {"start": start, "end": end, "now": _fmt_local(now), "tasks": tasks, "events": events}
    if notes:
        result["errors"] = notes
    return _with_stale_note(result)


def _kind(a: dict[str, Any]) -> str:
    types = a.get("submission_types") or []
    if a.get("is_quiz_assignment") or "online_quiz" in types:
        return "quiz"
    if "discussion_topic" in types:
        return "discussion"
    return "assignment"


_EFFORT = [  # (pattern, hours); first match wins
    (r"\bfinal (exam|test)\b|\bfinal\b", 8.0), (r"\b(mid ?term|exam|test)\b", 6.0),
    (r"\bproposal\b|\boutline\b", 2.0),
    (r"\b(project|paper|essay|report|presentation|portfolio|thesis)\b", 6.0),
    (r"\bquiz\b", 1.0), (r"\b(discussion|post|reply|response)\b", 0.75),
    (r"\b(reading|reflection|journal|survey)\b", 1.0),
    (r"\blab\b", 3.0), (r"\b(hw|homework|problem set|pset|worksheet|exercise)", 2.5),
]


def estimate_hours(name: str, points: float | None, kind: str = "assignment") -> float:
    """Rough effort guess from the title, type, and points. The agent refines it with the syllabus."""
    n = name.lower()
    if kind == "quiz":
        return 1.0
    if kind == "discussion":
        return 0.75
    for pattern, hours in _EFFORT:
        if re.search(pattern, n):
            return hours
    return max(0.5, min(5.0, round((points or 10) / 10 * 2) / 2))


def get_syllabus(course: str) -> dict[str, Any]:
    """A course's Canvas syllabus text and grade-group weights."""
    c = resolve_course(course)
    data = _fetch(f"syllabus:{c['id']}", f"courses/{c['id']}", {"include[]": "syllabus_body"})
    groups = _fetch(f"groups:{c['id']}", f"courses/{c['id']}/assignment_groups")
    weighted = bool(data.get("apply_assignment_group_weights", c.get("apply_assignment_group_weights")))
    text = _text(data.get("syllabus_body"), 8000)
    alias = _alias_for(c)
    return _with_stale_note({
        "course": c["name"],
        "canvas_weights": [{"group": g.get("name"), "weight_pct": g.get("group_weight")} for g in groups]
        if weighted else None,
        "weights_note": None if weighted else "Canvas doesn't weight this course's groups; check the syllabus text.",
        "syllabus": text or None,
        "note": None if text else (f"The Canvas syllabus page is empty. Look for a syllabus file with "
                                   f"search_materials (course '{alias or c['name']}')."),
    })


def _safe(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn Canvas failures into ValueErrors so the agent sees a clean message."""
    def wrapper(**kwargs: Any) -> Any:
        try:
            return fn(**kwargs)
        except CanvasError as e:
            raise ValueError(str(e)) from None
    wrapper.__doc__ = fn.__doc__
    return wrapper


_COURSE = {"type": "string", "description": "Course id, alias from config, or part of the course name/code."}
_RO = "Read-only."

TOOLS = [
    Tool("canvas_list_courses",
         f"List the student's active Canvas courses (id, name, code, term, alias). {_RO}",
         {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
         _safe(list_courses)),
    Tool("canvas_get_assignments",
         "List one course's assignments sorted by due date, with local due time, points, status "
         "(not submitted / submitted / graded / missing / overdue), and grade group weight. "
         f"Hides past work that's already done unless include_past is true. {_RO}",
         {"type": "object", "properties": {
             "course": _COURSE,
             "include_past": {"type": "boolean", "description": "Include past assignments that are done."}},
          "required": ["course"], "additionalProperties": False},
         _safe(get_assignments)),
    Tool("canvas_get_upcoming",
         "Everything due across all courses in the next N days (assignments, quizzes, discussions, "
         "calendar events, the student's own to-dos), sorted by due time, plus overdue/missing work "
         f"from the last 14 days. Best first call for planning. {_RO}",
         {"type": "object", "properties": {
             "days": {"type": "integer", "description": "Days ahead to look (1-60, default 7)."}},
          "required": [], "additionalProperties": False},
         _safe(get_upcoming)),
    Tool("canvas_get_rubric",
         "Get one assignment's instructions and rubric criteria with ratings. Use it to understand "
         f"what an assignment asks for or to check a draft against its rubric. {_RO}",
         {"type": "object", "properties": {
             "course": _COURSE,
             "assignment_id": {"type": "integer", "description": "Canvas assignment id."}},
          "required": ["course", "assignment_id"], "additionalProperties": False},
         _safe(get_rubric)),
    Tool("canvas_get_due_between",
         "All unfinished work due between two dates (inclusive) across every course, plus missing work "
         "from the 2 weeks before. Each task has its local due time, points, grade group, estimated % of "
         "the final grade (grade_impact_pct), a rough effort estimate (est_hours), and status. Also lists "
         f"calendar events in the range. {_RO}",
         {"type": "object", "properties": {
             "start": {"type": "string", "description": "First day, YYYY-MM-DD."},
             "end": {"type": "string", "description": "Last day, YYYY-MM-DD."}},
          "required": ["start", "end"], "additionalProperties": False},
         _safe(due_between)),
    Tool("canvas_get_syllabus",
         "One course's syllabus from Canvas (plain text) and its grade-group weights. Use it to find "
         f"how much exams, projects, and other categories count, and any due dates Canvas lacks. {_RO}",
         {"type": "object", "properties": {"course": _COURSE}, "required": ["course"],
          "additionalProperties": False},
         _safe(get_syllabus)),
]
