"""Turn a list of tasks with deadlines and effort estimates into a day-by-day calendar.

Pure logic, no model calls, so the schedule is the same every time and easy to test.

How it schedules, one day at a time:
1. Each day has a study budget (hours), from config or the student's overrides.
2. Work for a task must finish by its last work day: the due date, or the day before
   when it's due before noon (an exam at 9 AM is studied for the night before).
3. Tasks are served earliest-deadline first. Work due today beats overdue work (it can
   still be on time); overdue work beats everything due later. Ties go to the bigger
   share of the grade.
4. First, each task gets whatever it must have today to still finish in time, and
   overdue work gets up to `max_per_day`.
5. Then big tasks (more than `max_per_day` hours, like a project or exam prep) get their
   fair daily share: remaining hours spread evenly over the days left, aiming to finish
   a day early. This spaces out exam study instead of cramming it.
6. Then short tasks fill the day in deadline order, each in one sitting where it fits;
   leftover time goes to part of the next one (never leaving a sliver under 30 min).
7. If spreading leaves something unfinished, it re-plans front-loaded instead: each task
   takes up to `max_per_day` while hours are free, so the earliest work finishes first.
8. Anything that still can't fit before its deadline is reported as at risk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

STEP = 0.25       # hours; schedules are in quarter hours
MIN_BLOCK = 0.5   # no study blocks shorter than this, except to finish a task


@dataclass
class Task:
    id: str
    title: str
    course: str
    due: datetime            # local time
    hours: float
    grade_impact: float | None = None   # % of final grade
    overdue: bool = False
    remaining: float = 0.0

    def __post_init__(self) -> None:
        self.hours = max(STEP, _round(self.hours))
        self.remaining = self.hours

    def last_day(self, start: date) -> date:
        """Last day to work on it. Overdue work is due as soon as possible."""
        if self.overdue:
            return start
        d = self.due.date()
        return d - timedelta(days=1) if self.due.hour < 12 else d


@dataclass
class Block:
    task: Task
    hours: float


@dataclass
class Day:
    date: date
    budget: float
    blocks: list[Block] = field(default_factory=list)
    due: list[Task] = field(default_factory=list)

    @property
    def planned(self) -> float:
        return sum(b.hours for b in self.blocks)


@dataclass
class Schedule:
    start: date
    end: date
    days: list[Day]
    tasks: list[Task]

    @property
    def at_risk(self) -> list[Task]:
        return [t for t in self.tasks if t.remaining > 0]


def _round(h: float) -> float:
    return round(h / STEP) * STEP


def _floor(h: float) -> float:
    return int(h / STEP + 1e-9) * STEP


def build(tasks: list[Task], start: date, end: date, budget: Callable[[date], float],
          max_per_day: float = 3.0) -> Schedule:
    """Schedule `tasks` into the days from `start` to `end` (inclusive)."""
    schedule = _build(tasks, start, end, budget, max_per_day, spread=True)
    if not schedule.at_risk:
        return schedule
    for t in tasks:
        t.remaining = t.hours
    return _build(tasks, start, end, budget, max_per_day, spread=False)


def _build(tasks: list[Task], start: date, end: date, budget: Callable[[date], float],
           max_per_day: float, spread: bool) -> Schedule:
    days = [Day(start + timedelta(days=i), max(0.0, _floor(budget(start + timedelta(days=i)))))
            for i in range((end - start).days + 1)]
    by_date = {d.date: d for d in days}
    for t in tasks:
        due_day = days[0] if t.overdue else by_date.get(t.due.date())
        if due_day:
            due_day.due.append(t)

    for i, day in enumerate(days):
        today: dict[int, Block] = {}
        free = day.budget

        def give(t: Task, want: float, forced: bool = False) -> None:
            nonlocal free
            amount = min(want, t.remaining, _floor(free))
            if t.remaining - amount < MIN_BLOCK and t.remaining <= free:
                amount = t.remaining  # don't leave a sliver for another day
            amount = _floor(amount)
            if amount < STEP or (amount < MIN_BLOCK and amount < t.remaining and not forced):
                return
            if id(t) in today:
                today[id(t)].hours += amount
            else:
                today[id(t)] = Block(t, amount)
                day.blocks.append(today[id(t)])
            t.remaining = _round(t.remaining - amount)
            free -= amount

        def eligible(t: Task) -> bool:
            return t.remaining > 0 and (t.overdue or day.date <= t.last_day(start))

        def later_capacity(t: Task, until: date) -> float:
            return sum(min(d.budget, max_per_day) for d in days[i + 1:] if d.date <= until)

        order = sorted((t for t in tasks if eligible(t)),
                       key=lambda t: (max(t.last_day(start), day.date), t.overdue, -(t.grade_impact or 0.0), t.due))
        for t in order:   # what each task needs today to still finish in time; overdue work is ASAP
            must = min(t.remaining, max_per_day) if t.overdue else t.remaining - later_capacity(t, t.last_day(start))
            if must > 0:
                give(t, must, forced=True)
        if not spread:    # front-load: earliest deadline takes all it can
            for t in order:
                give(t, max_per_day - (today[id(t)].hours if id(t) in today else 0.0))
            continue
        big = [t for t in order if t.hours > max_per_day and not t.overdue]
        for t in big:     # big work gets its daily share first, so it starts early
            give(t, _share(t, day, days[i:], start, max_per_day) - (today[id(t)].hours if id(t) in today else 0.0))
        short = [t for t in order if t not in big]
        for t in short:   # then short tasks, whole, in deadline order, wherever they fit
            if id(t) not in today and (t.remaining <= free or t.overdue):
                give(t, max_per_day if t.overdue else t.remaining)
        for t in short:   # use leftover time on part of the next one, without leaving a sliver
            if t.remaining > 0 and free >= MIN_BLOCK:
                give(t, min(free, t.remaining - MIN_BLOCK))
    return Schedule(start, end, days, tasks)


def _share(t: Task, day: Day, ahead: list[Day], start: date, max_per_day: float) -> float:
    """Remaining hours spread over the work days left, at least MIN_BLOCK and at most max_per_day."""
    if t.overdue:
        return max_per_day
    target = t.last_day(start)
    if t.hours >= 3 and (target - day.date).days >= 1:
        target -= timedelta(days=1)  # aim to finish big work a day early
    n = sum(1 for d in ahead if d.date <= target and d.budget > 0) or 1
    per_day = -(-t.remaining / n // STEP) * STEP  # ceil to a quarter hour
    return min(max_per_day, max(per_day, min(MIN_BLOCK, t.remaining)))


# -- output -----------------------------------------------------------------------

def _h(hours: float) -> str:
    return f"{hours:g} h"


def _due_label(t: Task) -> str:
    return t.due.strftime("%a %b %-d, %-I:%M %p")


def to_dict(s: Schedule) -> dict:
    """Compact JSON for the agent."""
    out_days = []
    for d in s.days:
        if not d.blocks and not d.due:
            continue
        entry: dict = {"date": d.date.isoformat(), "weekday": d.date.strftime("%a"),
                       "work": [f"{b.task.title} ({b.task.course}): {_h(b.hours)}" for b in d.blocks]}
        if d.due:
            entry["due"] = [f"{t.title} ({t.course}): overdue since {_due_label(t)}, turn in ASAP" if t.overdue
                            else f"{t.title} ({t.course}) at {t.due.strftime('%-I:%M %p')}" for t in d.due]
        entry["free_hours"] = round(d.budget - d.planned, 2)
        out_days.append(entry)
    return {
        "range": f"{s.start.isoformat()} to {s.end.isoformat()}",
        "total_hours": round(sum(t.hours for t in s.tasks), 2),
        "budget_hours": round(sum(d.budget for d in s.days), 2),
        "days": out_days,
        "empty_days": [d.date.isoformat() for d in s.days if not d.blocks and not d.due],
        "tasks": [{"title": t.title, "course": t.course, "due": _due_label(t), "hours": t.hours,
                   "grade_impact_pct": t.grade_impact,
                   "work_days": [d.date.strftime("%a %-m/%-d") for d in s.days if any(b.task is t for b in d.blocks)]}
                  for t in sorted(s.tasks, key=lambda t: t.due)],
        "at_risk": [{"title": t.title, "course": t.course, "due": _due_label(t), "unscheduled_hours": t.remaining}
                    for t in s.at_risk],
    }


def to_markdown(s: Schedule, title: str = "Study calendar") -> str:
    """A week-by-week grid plus a task table, for saving to plans/."""
    lines = [f"# {title}: {s.start:%b %-d} to {s.end:%b %-d, %Y}", ""]
    first = s.start - timedelta(days=s.start.weekday())  # Monday of the first week
    by_date = {d.date: d for d in s.days}
    week = first
    while week <= s.end:
        dates = [week + timedelta(days=i) for i in range(7)]
        lines.append(f"## Week of {week:%b %-d}")
        lines.append("")
        lines.append("| " + " | ".join(f"{d:%a %-m/%-d}" for d in dates) + " |")
        lines.append("|" + "---|" * 7)
        cells = []
        for d in dates:
            day = by_date.get(d)
            if day is None:
                cells.append(" ")
                continue
            parts = [f"**Overdue:** {t.title} (was due {t.due:%-m/%-d})" if t.overdue
                     else f"**Due:** {t.title} {t.due:%-I:%M %p}" for t in day.due]
            parts += [f"{b.task.title} ({_h(b.hours)})" for b in day.blocks]
            cells.append("<br>".join(p.replace("|", "/") for p in parts) or "free")
        lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        week += timedelta(days=7)
    lines += ["## Tasks", "", "| Task | Course | Due | Est. time | Grade weight | Work days |", "|---|---|---|---|---|---|"]
    for t in sorted(s.tasks, key=lambda t: t.due):
        days = ", ".join(f"{d.date:%a %-m/%-d}" for d in s.days if any(b.task is t for b in d.blocks))
        weight = f"{t.grade_impact:g}%" if t.grade_impact is not None else "?"
        flag = " (overdue)" if t.overdue else ""
        lines.append(f"| {t.title}{flag} | {t.course} | {_due_label(t)} | {_h(t.hours)} | {weight} | {days} |"
                     .replace("\n", " "))
    if s.at_risk:
        lines += ["", "## At risk", ""]
        lines += [f"- {t.title} ({t.course}): {_h(t.remaining)} don't fit before {_due_label(t)}." for t in s.at_risk]
    lines += ["", "Time estimates are guesses. Adjust them and re-plan as you go.", ""]
    return "\n".join(lines)


def _ics_text(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def to_ics(s: Schedule, tzid: str, stamp: datetime) -> str:
    """iCalendar file: all-day work blocks (they don't mark you busy) and timed deadlines."""
    ts = stamp.strftime("%Y%m%dT%H%M%SZ")
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//cram//study plan//EN", "CALSCALE:GREGORIAN"]

    def event(uid: str, summary: str, lines: list[str]) -> None:
        out.extend(["BEGIN:VEVENT", f"UID:{uid}@cram", f"DTSTAMP:{ts}", f"SUMMARY:{_ics_text(summary)}", *lines,
                    "END:VEVENT"])

    for d in s.days:
        for i, b in enumerate(d.blocks):
            nxt = d.date + timedelta(days=1)
            event(f"work-{b.task.id}-{d.date:%Y%m%d}-{i}", f"Work: {b.task.title} ({_h(b.hours)})",
                  [f"DTSTART;VALUE=DATE:{d.date:%Y%m%d}", f"DTEND;VALUE=DATE:{nxt:%Y%m%d}", "TRANSP:TRANSPARENT",
                   f"DESCRIPTION:{_ics_text(f'{b.task.course}. Due {_due_label(b.task)}.')}"])
    for t in s.tasks:
        if t.overdue or not (s.start <= t.due.date() <= s.end):
            continue
        event(f"due-{t.id}", f"Due: {t.title}",
              [f"DTSTART;TZID={tzid}:{t.due:%Y%m%dT%H%M%S}", f"DTEND;TZID={tzid}:{t.due:%Y%m%dT%H%M%S}",
               f"DESCRIPTION:{_ics_text(t.course)}"])
    out.append("END:VCALENDAR")
    return "\r\n".join(out) + "\r\n"
