"""Canvas client + tools against a mocked Canvas (offline)."""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx
import pytest

from agent.canvas import CanvasClient, CanvasError
from agent.config import Config, get_config
from agent.tools import canvas as ct
from agent.tools.registry import all_tools
from tests.fixtures import fake_canvas as fc


@pytest.fixture(autouse=True)
def fake_canvas(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[httpx.Request]]:
    log: list[httpx.Request] = []
    fc.install(log)
    cfg = Config(model="m", timezone="America/Chicago", course_aliases={"dm": "Data Mining", "stats": "STAT 1200"})
    monkeypatch.setattr(ct, "get_config", lambda: cfg)
    yield log
    ct.set_client(None)


def test_client_is_get_only_and_has_no_write_methods() -> None:
    for name in ("post", "put", "patch", "delete", "request"):
        assert not hasattr(CanvasClient, name)


def test_client_follows_pagination_on_same_host_only() -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "page=2" in str(req.url):
            return httpx.Response(200, json=[{"id": 2}])
        return httpx.Response(200, json=[{"id": 1}],
                              headers={"Link": f'<{fc.BASE}/api/v1/courses?page=2&per_page=100>; rel="next"'})

    c = CanvasClient(fc.BASE, "t", transport=httpx.MockTransport(handler))
    assert c.get("courses") == [{"id": 1}, {"id": 2}]

    evil = CanvasClient(fc.BASE, "t", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=[], headers={"Link": '<https://evil.example/x>; rel="next"'})))
    with pytest.raises(CanvasError, match="another host"):
        evil.get("courses")


def test_bad_token_gives_friendly_error() -> None:
    c = CanvasClient(fc.BASE, "wrong", transport=fc.transport())
    with pytest.raises(CanvasError, match="token"):
        c.get("courses")


def test_missing_config_message() -> None:
    with pytest.raises(CanvasError, match="CANVAS_TOKEN"):
        CanvasClient("", "")


def test_list_courses_skips_restricted_and_shows_aliases() -> None:
    courses = ct.list_courses()["courses"]
    assert [c["id"] for c in courses] == [101, 102, 103]
    assert {c["name"]: c["alias"] for c in courses}["Data Mining"] == "dm"


def test_upcoming_sorted_with_overdue_split_out(fake_canvas: list[httpx.Request]) -> None:
    out = ct.get_upcoming(days=14)
    assert [x["title"] for x in out["overdue"]] == ["HW 7: t-tests in R"]
    titles = [x["title"] for x in out["upcoming"]]
    assert titles[:3] == ["Lab 6: Decision Trees", "Quiz 9: Eigenvalues", "Email advisor about spring classes"]
    assert titles.index("Final Exam") == len(titles) - 1
    assert "HW 6: Confidence intervals" not in titles + [x["title"] for x in out["overdue"]]
    by_title = {x["title"]: x for x in out["upcoming"]}
    assert by_title["Lab 6: Decision Trees"]["due"] == "Wed Dec 2, 11:59 PM"      # local time
    assert by_title["Lab 6: Decision Trees"]["due_in"] == "in 9 hours"
    assert by_title["Project proposal"]["status"] == "submitted"
    assert by_title["Midterm review session"]["status"] == "event"
    assert by_title["Email advisor about spring classes"]["status"] == "marked done"
    req = next(r for r in fake_canvas if r.url.path.endswith("planner/items"))
    assert req.url.params["end_date"].startswith("2026-12-16")


def test_upcoming_clamps_days() -> None:
    assert ct.get_upcoming(days=500)["window_days"] == 60


def test_assignments_by_alias_with_weights_and_status() -> None:
    out = ct.get_assignments("dm")
    names = [a["name"] for a in out["assignments"]]
    assert names == ["Lab 6: Decision Trees", "Final Exam", "Reading reflection (optional)"]  # graded lab hidden
    lab = out["assignments"][0]
    assert lab["group"] == "Labs (30% of grade)" and lab["status"] == "not submitted" and lab["has_rubric"]
    assert out["assignments"][1]["status"] == "no online submission"
    assert len(ct.get_assignments("101", include_past=True)["assignments"]) == 4


def test_course_resolution_errors() -> None:
    with pytest.raises(ValueError, match="No active course"):
        ct.resolve_course("organic chemistry")
    with pytest.raises(ValueError, match="more than one"):
        ct.resolve_course("a")  # matches several names


def test_rubric_parsed_to_plain_text() -> None:
    r = ct.get_rubric("Data Mining", 5002)
    assert r["instructions"].startswith("Train a decision tree on the iris data.")
    assert "- Report accuracy" in r["instructions"]
    assert [c["criterion"] for c in r["rubric"]] == ["Model accuracy reported", "Overfitting explanation"]
    assert r["rubric"][0]["details"] == "Uses a held-out test set"


def test_tools_registered_and_errors_are_clean() -> None:
    tools = all_tools()
    out = json.loads(tools["canvas_get_upcoming"].run({"days": 3}))
    assert "upcoming" in out
    ct.set_client(CanvasClient(fc.BASE, "wrong", transport=fc.transport()))
    with pytest.raises(ValueError, match="rejected the token"):
        tools["canvas_list_courses"].run({})


def test_only_get_requests_sent(fake_canvas: list[httpx.Request]) -> None:
    ct.get_upcoming()
    ct.get_assignments("dm")
    ct.get_rubric("dm", 5002)
    assert fake_canvas and {r.method for r in fake_canvas} == {"GET"}


def test_offline_falls_back_to_cached_canvas_data() -> None:
    first = ct.get_assignments("dm")                     # online: cached in memory
    assert "offline_note" not in first

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    ct.set_client(CanvasClient(fc.BASE, "test-token", transport=httpx.MockTransport(down)))
    again = ct.get_assignments("dm")
    assert again["assignments"] == first["assignments"]
    assert "cached data" in again["offline_note"]
    assert "cached data" in ct.list_courses()["offline_note"]
    with pytest.raises(CanvasError):                      # nothing cached for the planner yet
        ct.get_upcoming(3)


def test_auth_errors_never_use_cache() -> None:
    ct.get_assignments("dm")
    ct.set_client(CanvasClient(fc.BASE, "wrong", transport=fc.transport()))
    with pytest.raises(CanvasError, match="token"):
        ct.get_assignments("dm")
