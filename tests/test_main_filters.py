import pytest

from agent_hub import main_tasks


def row(name, project="/a", lead="kiro", state="completed", running=False, attention=False,
        archived=False, flagged=False, updated=0):
    return {
        "main_id": name, "project": project, "lead_worker": lead, "state": state,
        "is_running": running, "needs_attention": attention, "archived": archived,
        "flagged": flagged, "updated_at": updated,
    }


ROWS = [
    row("t50", project="/b", lead="codex", state="reviewing", running=True, updated=50),
    row("t45", state="validating", running=True, attention=True, updated=45),
    row("t40", state="abnormal", running=True, attention=True, updated=40),
    row("t30", state="running", attention=True, updated=30),
    row("t20", state="validating", updated=20),
    row("t15", project="/c", state="unverified", flagged=True, updated=15),
    row("t10", state="completed", running=True, attention=True, archived=True, updated=10),
    row("t9", project="/c", state="completed", archived=True, flagged=True, updated=9),
    row("t5", project="/b", lead=None, state="attention", updated=5),
]

FACETS = {
    "active": 7, "archived": 2, "running": 3, "attention": 3, "validating": 2,
    "reviewing": 1, "completed": 0, "abnormal": 1, "unverified": 1, "succeeded": 0,
}


def install(monkeypatch, rows=ROWS):
    seen = {}
    index = {"tasks": rows, "projects": ["/a", "/b", "/c"], "exceptions": [{"task_id": "e", "reason": "x"}],
             "counts": {"records": 1, "assigned": 1, "main": 9, "exceptions": 1, "archived": 2, "flagged": 2},
             "marker": "keep"}

    def fake(settings, *, search=""):
        seen["settings"] = settings
        seen["search"] = search
        return index

    monkeypatch.setattr(main_tasks, "rebuild", fake)
    return seen


def ids(result):
    return [item["main_id"] for item in result["tasks"]]


def test_invalid_filters_raise(monkeypatch):
    install(monkeypatch, [])
    for kwargs in ({"scope": "ALL"}, {"state": "passed"}, {"state": "fixing"}, {"offset": -1},
                   {"limit": 0}, {"limit": 101}, {"since": True}, {"since": False},
                   {"since": float("nan")}, {"until": float("inf")}, {"until": "10"}):
        with pytest.raises(ValueError, match="筛选或分页参数无效"):
            main_tasks.query(object(), **kwargs)


def test_state_overlap_is_independent_of_scope_and_facets(monkeypatch):
    install(monkeypatch)
    listed = main_tasks.query(object())
    assert ids(listed) == ["t50", "t45", "t40", "t30", "t20", "t15", "t5"]
    assert listed["facets"] == FACETS
    assert listed["total"] == listed["facets"]["active"] == 7
    assert ids(main_tasks.query(object(), state="running")) == ["t50", "t45", "t40"]
    assert ids(main_tasks.query(object(), state="attention")) == ["t45", "t40", "t30"]
    assert ids(main_tasks.query(object(), state="validating")) == ["t45", "t20"]
    assert main_tasks.query(object(), state="completed")["total"] == 0
    assert ids(main_tasks.query(object(), scope="all", state="running")) == ["t50", "t45", "t40", "t10"]
    assert ids(main_tasks.query(object(), scope="all", state="attention")) == ["t45", "t40", "t30", "t10"]
    assert ids(main_tasks.query(object(), scope="all", state="completed")) == ["t10", "t9"]
    assert ids(main_tasks.query(object(), scope="archived")) == ["t10", "t9"]
    assert ids(main_tasks.query(object(), scope="archived", state="running")) == ["t10"]
    assert ids(main_tasks.query(object(), scope="flagged")) == ["t15"]
    assert main_tasks.query(object(), scope="flagged", state="completed")["total"] == 0
    assert ids(main_tasks.query(object(), scope="all")) == [item["main_id"] for item in ROWS]
    for kwargs in ({"state": "running"}, {"scope": "archived"}, {"scope": "flagged"}):
        assert main_tasks.query(object(), **kwargs)["facets"] == FACETS


def test_lead_time_project_and_project_counts(monkeypatch):
    install(monkeypatch)
    narrowed = main_tasks.query(object(), lead="kiro", project="/a", since=20, until=45)
    assert ids(narrowed) == ["t40", "t30", "t20"]
    assert narrowed["facets"] == {
        "active": 3, "archived": 0, "running": 1, "attention": 2, "validating": 1,
        "reviewing": 0, "completed": 0, "abnormal": 1, "unverified": 0, "succeeded": 0,
    }
    assert main_tasks.query(object(), since=20, until=20)["facets"]["active"] == 0
    assert main_tasks.query(object(), since=45, until=20)["total"] == 0
    assert main_tasks.query(object(), lead="Codex")["total"] == 0
    assert ids(main_tasks.query(object(), lead="kiro")) == ["t45", "t40", "t30", "t20", "t15"]

    active = main_tasks.query(object(), project="/b")
    assert active["project_counts"] == {"/b": 2, "/a": 4, "/c": 1}
    assert sum(active["project_counts"].values()) == 7
    assert active["total"] == active["facets"]["active"] == 2
    assert ids(active) == ["t50", "t5"]
    assert active["facets"]["running"] == 1 and active["facets"]["attention"] == 0
    attention = main_tasks.query(object(), project="/b", state="attention")
    assert attention["total"] == 0 and attention["project_counts"] == {"/a": 3}
    assert attention["facets"] == active["facets"]
    everyone = main_tasks.query(object(), scope="all", project="/a")
    assert everyone["project_counts"] == {"/b": 2, "/a": 5, "/c": 2}
    assert everyone["total"] == 5
    assert main_tasks.query(object(), scope="flagged")["project_counts"] == {"/c": 1}


def test_pagination_does_not_change_counts_and_index_is_kept(monkeypatch):
    seen = install(monkeypatch)
    settings = object()
    page = main_tasks.query(settings, q="  MiX ", offset=1, limit=2)
    assert seen["settings"] is settings and seen["search"] == "mix"
    assert ids(page) == ["t45", "t40"] and page["total"] == 7
    assert page["facets"] == FACETS and page["project_counts"] == {"/b": 2, "/a": 4, "/c": 1}
    assert page["counts"]["main"] == 9 and page["projects"] == ["/a", "/b", "/c"]
    assert page["exceptions"] == [{"task_id": "e", "reason": "x"}] and page["marker"] == "keep"
    assert main_tasks.query(object(), since=0, until=6)["tasks"][0]["main_id"] == "t5"


def test_web_forwards_main_filters(monkeypatch):
    captured = []

    def fake_query(settings, **kwargs):
        captured.append((settings, kwargs))
        return {"tasks": [], "total": 0}

    monkeypatch.setattr(main_tasks, "query", fake_query)
    monkeypatch.setattr("agent_hub.config.load_settings", lambda: {"sentinel": True})
    from starlette.testclient import TestClient
    from agent_hub.web import create_app

    with TestClient(create_app("tok", 8765), base_url="http://127.0.0.1:8765") as client:
        headers = {"Authorization": "Bearer tok"}
        ok = client.get("/api/main-tasks", headers=headers, params={
            "q": " Ab ", "project": "/a", "scope": "all", "offset": "2", "limit": "5",
            "lead": "kiro", "state": "attention", "since": "10", "until": "20.5",
        })
        zero = client.get("/api/main-tasks", headers=headers, params={"since": "0", "until": "-1"})
        omitted = client.get("/api/main-tasks", headers=headers)
        bad = client.get("/api/main-tasks", headers=headers, params={"since": "soon"})
    assert ok.status_code == zero.status_code == omitted.status_code == 200
    assert bad.status_code == 400
    assert [item[0] for item in captured] == [{"sentinel": True}] * 3
    assert captured[0][1] == {
        "q": " Ab ", "project": "/a", "scope": "all", "offset": 2, "limit": 5,
        "lead": "kiro", "state": "attention", "since": 10, "until": 20.5,
    }
    assert captured[1][1]["since"] == 0 and captured[1][1]["until"] == -1
    assert captured[2][1]["since"] is captured[2][1]["until"] is None
    assert captured[2][1]["lead"] == captured[2][1]["state"] == captured[2][1]["q"] == ""
    assert captured[2][1]["scope"] == "active" and captured[2][1]["offset"] == 0
