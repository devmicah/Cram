"""A fake Canvas for offline tests and evals. All data is made up.

"Now" is fixed at Wed 2026-12-02 15:00 Central (21:00 UTC).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

NOW = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
BASE = "https://fake.instructure.com"

COURSES = [
    {"id": 101, "name": "Data Mining", "course_code": "CSC 3500", "term": {"name": "Fall 2026"},
     "apply_assignment_group_weights": True},
    {"id": 102, "name": "Linear Algebra", "course_code": "MATH 2400", "term": {"name": "Fall 2026"}},
    {"id": 103, "name": "Intro Statistics with R", "course_code": "STAT 1200", "term": {"name": "Fall 2026"}},
    {"id": 999, "access_restricted_by_date": True},  # Canvas returns these without names
]

GROUPS = {101: [{"id": 1, "name": "Labs", "group_weight": 30}, {"id": 2, "name": "Exams", "group_weight": 50}]}

ASSIGNMENTS = {
    101: [
        {"id": 5001, "name": "Lab 5: Clustering", "due_at": "2026-11-25T05:59:00Z", "points_possible": 20,
         "assignment_group_id": 1, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "graded", "submitted_at": "2026-11-24T20:00:00Z"}},
        {"id": 5002, "name": "Lab 6: Decision Trees", "due_at": "2026-12-03T05:59:00Z", "points_possible": 20,
         "assignment_group_id": 1, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "unsubmitted"}, "rubric": [{"id": "r1"}]},
        {"id": 5003, "name": "Final Exam", "due_at": "2026-12-15T21:00:00Z", "points_possible": 100,
         "assignment_group_id": 2, "submission_types": ["on_paper"], "submission": {"workflow_state": "unsubmitted"}},
        {"id": 5004, "name": "Reading reflection (optional)", "due_at": None, "points_possible": 0,
         "assignment_group_id": 1, "submission_types": ["online_text_entry"], "submission": {}},
    ],
    102: [
        {"id": 7001, "name": "Quiz 9: Eigenvalues", "due_at": "2026-12-04T05:59:00Z", "points_possible": 10,
         "assignment_group_id": 3, "submission_types": ["online_quiz"], "is_quiz_assignment": True,
         "submission": {"workflow_state": "unsubmitted"}},
        {"id": 7002, "name": "HW 8: Diagonalization", "due_at": "2026-12-10T05:59:00Z", "points_possible": 30,
         "assignment_group_id": 3, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "unsubmitted"}},
        {"id": 7003, "name": "HW 6: Determinants", "due_at": "2026-11-20T05:59:00Z", "points_possible": 30,
         "assignment_group_id": 3, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "graded", "submitted_at": "2026-11-19T20:00:00Z"}},
    ],
    103: [
        {"id": 8000, "name": "HW 6: Confidence intervals", "due_at": "2026-11-23T05:59:00Z", "points_possible": 25,
         "assignment_group_id": 4, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "graded", "submitted_at": "2026-11-22T20:00:00Z"}},
        {"id": 8001, "name": "HW 7: t-tests in R", "due_at": "2026-11-30T05:59:00Z", "points_possible": 25,
         "assignment_group_id": 4, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "unsubmitted", "missing": True}},
        {"id": 8002, "name": "Project proposal", "due_at": "2026-12-05T05:59:00Z", "points_possible": 15,
         "assignment_group_id": 4, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "submitted", "submitted_at": "2026-12-01T20:00:00Z"}},
        {"id": 8003, "name": "Final project report", "due_at": "2026-12-12T05:59:00Z", "points_possible": 100,
         "assignment_group_id": 4, "submission_types": ["online_upload"],
         "submission": {"workflow_state": "unsubmitted"}},
    ],
}

SYLLABUS = {
    101: "<h2>Grading</h2><p>Labs 30%, Exams 50%, Participation 20%.</p>",
    102: "",
    103: "<h2>Grading</h2><ul><li>Homework 40%</li><li>Final project 60%</li></ul>"
         "<p>The final project report is due Fri Dec 11.</p>",
}

RUBRIC_ASSIGNMENT = {
    "id": 5002, "name": "Lab 6: Decision Trees", "due_at": "2026-12-03T05:59:00Z", "points_possible": 20,
    "description": "<p>Train a decision tree on the <b>iris</b> data.</p><ul><li>Report accuracy</li>"
                   "<li>Explain overfitting</li></ul>",
    "rubric": [
        {"id": "r1", "description": "Model accuracy reported", "long_description": "<p>Uses a held-out test set</p>",
         "points": 8, "ratings": [{"description": "Full", "points": 8}, {"description": "None", "points": 0}]},
        {"id": "r2", "description": "Overfitting explanation", "points": 12,
         "ratings": [{"description": "Clear and correct", "points": 12, "long_description": "Mentions depth"},
                     {"description": "Missing", "points": 0}]},
    ],
}


def _planner(kind: str, pid: int, title: str, due: str, course: tuple[int, str] | None,
             subs: Any = False, points: float | None = None, done: bool = False) -> dict[str, Any]:
    return {
        "plannable_type": kind, "plannable_id": pid, "plannable_date": due,
        "plannable": {"title": title, "due_at": due if kind != "calendar_event" else None, "points_possible": points},
        "course_id": course[0] if course else None, "context_name": course[1] if course else None,
        "submissions": subs, "planner_override": {"marked_complete": True} if done else None,
    }


DM, LA, ST = (101, "Data Mining"), (102, "Linear Algebra"), (103, "Intro Statistics with R")
PLANNER = [
    # Shuffled on purpose: the tool must sort.
    _planner("assignment", 5003, "Final Exam", "2026-12-15T21:00:00Z", DM, {"submitted": False}, 100),
    _planner("quiz", 7001, "Quiz 9: Eigenvalues", "2026-12-04T05:59:00Z", LA, {"submitted": False}, 10),
    _planner("assignment", 8001, "HW 7: t-tests in R", "2026-11-30T05:59:00Z", ST,
             {"submitted": False, "missing": True}, 25),                                 # missing
    _planner("assignment", 5002, "Lab 6: Decision Trees", "2026-12-03T05:59:00Z", DM, {"submitted": False}, 20),
    _planner("assignment", 8000, "HW 6: Confidence intervals", "2026-11-23T05:59:00Z", ST,
             {"submitted": True, "graded": True}, 25),                                   # done, past
    _planner("calendar_event", 9001, "Midterm review session", "2026-12-07T23:00:00Z", LA),
    _planner("assignment", 8002, "Project proposal", "2026-12-05T05:59:00Z", ST, {"submitted": True}, 15),
    _planner("planner_note", 1, "Email advisor about spring classes", "2026-12-04T18:00:00Z", None, done=True),
]


def transport(log: list[httpx.Request] | None = None,
              planner: list[dict[str, Any]] | None = None) -> httpx.MockTransport:
    """MockTransport that serves the data above. Records requests into `log`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request)
        if request.method != "GET":
            return httpx.Response(405)
        if request.headers.get("Authorization") != "Bearer test-token":
            return httpx.Response(401, json={"errors": [{"message": "Invalid access token."}]})
        path = request.url.path.removeprefix("/api/v1/")
        parts = path.split("/")
        if path == "courses":
            return httpx.Response(200, json=COURSES)
        if path == "planner/items":
            return httpx.Response(200, json=planner if planner is not None else PLANNER)
        if len(parts) == 2 and parts[0] == "courses" and parts[1].isdigit():
            cid = int(parts[1])
            course = next((c for c in COURSES if c["id"] == cid), None)
            if course is None:
                return httpx.Response(404, json={"errors": [{"message": "not found"}]})
            return httpx.Response(200, json={**course, "syllabus_body": SYLLABUS.get(cid, "")})
        if len(parts) == 3 and parts[0] == "courses" and parts[2] == "assignment_groups":
            return httpx.Response(200, json=GROUPS.get(int(parts[1]), []))
        if len(parts) == 3 and parts[0] == "courses" and parts[2] == "assignments":
            return httpx.Response(200, json=ASSIGNMENTS.get(int(parts[1]), []))
        if len(parts) == 4 and parts[2] == "assignments" and parts[3] == str(RUBRIC_ASSIGNMENT["id"]):
            return httpx.Response(200, json=RUBRIC_ASSIGNMENT)
        return httpx.Response(404, json={"errors": [{"message": "not found"}]})

    return httpx.MockTransport(handler)


def install(log: list[httpx.Request] | None = None, now: Callable[[], datetime] = lambda: NOW,
            planner: list[dict[str, Any]] | None = None) -> None:
    """Point the Canvas tools at this fake Canvas with a fixed clock."""
    from agent.canvas import CanvasClient
    from agent.tools import canvas as canvas_tools

    canvas_tools.set_client(CanvasClient(BASE, "test-token", transport=transport(log, planner)))
    canvas_tools._now = now


def dumps(obj: Any) -> str:
    return json.dumps(obj, indent=2)
