"""Date-range planning: grade impact, effort guesses, the scheduler, and saved files (offline)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agent import planner
from agent.config import Config
from agent.tools import canvas as ct
from agent.tools import plan as pt
from agent.tools.registry import all_tools
from tests.fixtures import fake_canvas as fc

TZ = ZoneInfo("America/Chicago")


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    fc.install()
    pt.set_output_dir(None)
    c = Config(model="m", timezone="America/Chicago", course_aliases={"dm": "Data Mining"},
               plans_path=tmp_path / "plans", study_hours={"weekday": 3.0, "weekend": 4.0})
    monkeypatch.setattr(ct, "get_config", lambda: c)
    monkeypatch.setattr(pt, "get_config", lambda: c)
    yield c
    ct.set_client(None)


def task(title: str, due: str, hours: float, impact: float | None = None, overdue: bool = False) -> planner.Task:
    return planner.Task(title, title, "C", datetime.fromisoformat(due).replace(tzinfo=TZ), hours, impact, overdue)


def flat(budget: float):
    return lambda d: budget


# -- scheduler -----------------------------------------------------------------

def test_earliest_deadline_first_and_finishes_on_time() -> None:
    a, b = task("A", "2026-12-03 23:59", 2), task("B", "2026-12-05 23:59", 2)
    s = planner.build([b, a], date(2026, 12, 2), date(2026, 12, 6), flat(2))
    assert s.days[0].blocks[0].task is a
    assert not s.at_risk
    last_b = max(d.date for d in s.days if any(x.task is b for x in d.blocks))
    assert last_b <= date(2026, 12, 5)


def test_morning_deadline_means_finish_the_day_before() -> None:
    exam = task("Exam", "2026-12-04 09:00", 4)
    s = planner.build([exam], date(2026, 12, 2), date(2026, 12, 6), flat(3))
    worked = [d.date for d in s.days if d.blocks]
    assert max(worked) == date(2026, 12, 3)


def test_long_task_is_spread_out_and_finished_a_day_early() -> None:
    exam = task("Exam", "2026-12-10 23:59", 9)
    s = planner.build([exam], date(2026, 12, 1), date(2026, 12, 10), flat(5), max_per_day=3)
    per_day = {d.date.day: d.planned for d in s.days if d.blocks}
    assert sum(per_day.values()) == 9 and max(per_day.values()) <= 1.0
    assert min(per_day.values()) >= planner.MIN_BLOCK
    assert sorted(per_day) == list(range(1, 10))  # Dec 1-9: spaced out, done the day before


def test_short_tasks_are_done_in_one_sitting() -> None:
    small = [task(f"Ex {i}", "2026-12-10 23:59", 1.5) for i in range(4)]
    s = planner.build(small, date(2026, 12, 1), date(2026, 12, 10), flat(3))
    blocks = [b for d in s.days for b in d.blocks]
    assert len(blocks) == 4 and all(b.hours == 1.5 for b in blocks)


def test_front_loads_when_spreading_would_not_fit() -> None:
    big, soon = task("Big", "2026-12-06 23:59", 10), task("Soon", "2026-12-03 23:59", 4)
    s = planner.build([big, soon], date(2026, 12, 2), date(2026, 12, 6), flat(3), max_per_day=3)
    assert not s.at_risk
    assert sum(d.planned for d in s.days) == 14


def test_cap_is_lifted_when_needed_to_finish() -> None:
    t = task("Paper", "2026-12-02 23:59", 5)
    s = planner.build([t], date(2026, 12, 2), date(2026, 12, 3), flat(6), max_per_day=3)
    assert s.days[0].planned == 5 and not s.at_risk


def test_ties_go_to_bigger_grade_share() -> None:
    small, big = task("Small", "2026-12-04 23:59", 1, 2.0), task("Big", "2026-12-04 23:59", 1, 20.0)
    s = planner.build([small, big], date(2026, 12, 2), date(2026, 12, 4), flat(1))
    assert s.days[0].blocks[0].task is big


def test_overdue_goes_first_and_reports_what_does_not_fit() -> None:
    late = task("Late HW", "2026-11-30 23:59", 2, overdue=True)
    huge = task("Huge", "2026-12-03 23:59", 20)
    s = planner.build([huge, late], date(2026, 12, 2), date(2026, 12, 3), flat(4))
    assert s.days[0].blocks[0].task is late
    assert [t.title for t in s.at_risk] == ["Huge"] and huge.remaining > 0


def test_due_today_beats_overdue_and_overdue_carries_over() -> None:
    late = task("Late HW", "2026-11-30 23:59", 3, overdue=True)
    tonight = task("Tonight", "2026-12-02 23:59", 3)
    s = planner.build([late, tonight], date(2026, 12, 2), date(2026, 12, 4), flat(3))
    assert [b.task.title for b in s.days[0].blocks] == ["Tonight"]
    assert [b.task.title for b in s.days[1].blocks] == ["Late HW"] and not s.at_risk


def test_days_off_get_no_work() -> None:
    t = task("T", "2026-12-08 23:59", 6)
    s = planner.build([t], date(2026, 12, 5), date(2026, 12, 8), lambda d: 0 if d.weekday() >= 5 else 3)
    assert all(not d.blocks for d in s.days if d.date.weekday() >= 5)


# -- Canvas range + estimates -----------------------------------------------------

def test_due_between_filters_and_computes_grade_impact(cfg: Config) -> None:
    out = ct.due_between("2026-12-02", "2026-12-16")
    titles = [t["title"] for t in out["tasks"]]
    assert "HW 7: t-tests in R" in titles                     # missing work from before the range
    assert "Project proposal" not in titles                    # submitted
    assert "Lab 5: Clustering" not in titles and "HW 6: Determinants" not in titles  # graded
    lab6 = next(t for t in out["tasks"] if t["title"] == "Lab 6: Decision Trees")
    # Labs are 30% of the grade; Lab 5 + Lab 6 are the only pointed labs (20 + 20).
    assert lab6["grade_impact_pct"] == 15.0 and lab6["grade_basis"] == "group weights"
    final = next(t for t in out["tasks"] if t["title"] == "Final Exam")
    assert final["grade_impact_pct"] == 50.0 and final["est_hours"] == 8.0
    quiz = next(t for t in out["tasks"] if t["title"].startswith("Quiz 9"))
    assert quiz["type"] == "quiz" and quiz["est_hours"] == 1.0
    assert out["events"][0]["title"] == "Midterm review session"
    assert next(t for t in out["tasks"] if t["title"].startswith("HW 7"))["overdue"] is True


def test_due_between_rejects_bad_ranges(cfg: Config) -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        ct.due_between("Dec 1", "Dec 9")
    with pytest.raises(ValueError, match="before"):
        ct.due_between("2026-12-09", "2026-12-01")


def test_syllabus_tool(cfg: Config) -> None:
    out = ct.get_syllabus("Intro Statistics")
    assert "Final project 60%" in out["syllabus"] and out["canvas_weights"] is None
    assert "search_materials" in ct.get_syllabus("Linear Algebra")["note"]
    assert ct.get_syllabus("dm")["canvas_weights"][1] == {"group": "Exams", "weight_pct": 50}


@pytest.mark.parametrize("name,points,kind,hours", [
    ("Final Exam", 100, "assignment", 8.0), ("Midterm 2", 50, "assignment", 6.0),
    ("Essay 3: Place", 50, "assignment", 6.0), ("Project proposal", 15, "assignment", 2.0),
    ("Quiz 9", 10, "quiz", 1.0), ("Week 4 discussion", 5, "discussion", 0.75),
    ("Lab 6", 20, "assignment", 3.0), ("HW 8", 30, "assignment", 2.5), ("Chapter 4 problems", 40, "assignment", 4.0),
])
def test_effort_estimates(name: str, points: float, kind: str, hours: float) -> None:
    assert ct.estimate_hours(name, points, kind) == hours


# -- build_schedule tool -----------------------------------------------------------

def test_build_schedule_tool_saves_md_and_ics(cfg: Config) -> None:
    out = pt.build_schedule("2026-12-02", "2026-12-15", hours={"5003": 10}, skip=[7002],
                            day_hours={"sat": 0, "2026-12-08": 1},
                            extra=[{"title": "Read ch 6", "course": "linalg", "due": "2026-12-09", "hours": 1}])
    assert not out["at_risk"]
    titles = [t["title"] for t in out["tasks"]]
    assert "HW 8: Diagonalization" not in titles and "Read ch 6" in titles
    final = next(t for t in out["tasks"] if t["title"] == "Final Exam")
    assert final["hours"] == 10
    sat = [d for d in out["days"] if d["weekday"] == "Sat"]
    assert all(not d["work"] for d in sat)
    dec8 = next(d for d in out["days"] if d["date"] == "2026-12-08")
    assert sum(float(w.rsplit(": ", 1)[1].split()[0]) for w in dec8["work"]) <= 1
    first, second = out["days"][0], out["days"][1]
    # Lab 6 is due tonight and Quiz 9 Thursday night, so each beats the overdue HW 7 on its day.
    assert first["date"] == "2026-12-02" and first["work"][0].startswith("Lab 6")
    assert any("overdue" in d for d in first["due"])
    assert [w.split(":")[0] for w in second["work"][:2]] == ["Quiz 9", "HW 7"]

    md = (cfg.plans_path / "2026-12-02_to_2026-12-15.md").read_text()
    ics = (cfg.plans_path / "2026-12-02_to_2026-12-15.ics").read_text()
    assert "## Week of Nov 30" in md and "Final Exam" in md and "| 15% |" in md
    assert ics.startswith("BEGIN:VCALENDAR") and ics.count("BEGIN:VEVENT") > 5
    assert "SUMMARY:Due: Final Exam" in ics and "DTSTART;TZID=America/Chicago:20261215T150000" in ics
    assert out["saved"]["calendar_file"].endswith(".ics")


def test_build_schedule_registered_and_validated(cfg: Config) -> None:
    tool = all_tools()["build_schedule"]
    with pytest.raises(ValueError):
        tool.run({"start": "2026-12-02"})
    with pytest.raises(ValueError, match="title and a due"):
        tool.run({"start": "2026-12-02", "end": "2026-12-05", "extra": [{"title": "x"}]})
