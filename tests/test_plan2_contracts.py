"""A0 外部契约。只用临时记录、真实 HTTP/MCP 入口和本地假 CLI。"""
import json
import shlex
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agent_hub import config, hub, main_tasks, server, web

FIRST = "20261220-100000-codex-111111"
SECOND = "20261220-100000-codex-222222"
CHILD = "20261220-100000-dsh-333333"


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    for key in ("HOME", "ENV_FILE", "STEERING_FILE", "ALLOWED_ROOTS"):
        monkeypatch.setenv("AGENT_HUB_" + key, str(work if key == "ALLOWED_ROOTS" else tmp_path / key))
    monkeypatch.setenv("AGENT_HUB_DSH_CMD", shlex.join([sys.executable, str(Path(__file__).with_name("fake_worker.py"))]))
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    settings = config.load_settings()
    assert settings.home == tmp_path / "HOME"
    yield settings
    for folder in (settings.home / "tasks").glob("*"):
        if folder.is_dir() and hub.TASK_ID_RE.fullmatch(folder.name) and hub._status(folder)["status"] == "running":
            hub.cancel(folder.name, settings)


@pytest.fixture
def client(env):
    with TestClient(web.create_app("test-token", 8766), base_url="http://127.0.0.1:8766",
                    headers={"Authorization": "Bearer test-token"}) as http:
        yield http


def record(env, tid, **fields):
    folder = env.home / "tasks" / tid
    folder.mkdir(parents=True)
    # 老记录没有 main_id、unit_id 和显式 id。
    meta = dict(worker=tid.split("-")[2], cwd=str(env.allowed_roots[0]), prompt="sample", created_at=1,
                argv=["fake-worker"], timeout_s=60, **fields)
    (folder / "meta.json").write_text(json.dumps(meta))
    (folder / "result.json").write_text(json.dumps(dict(status="succeeded", finished_at=2, duration_s=1)))
    return folder


def snapshot(home):
    return {p.relative_to(home): (p.stat().st_mtime_ns, p.read_bytes()) for p in home.rglob("*") if p.is_file()}


async def call(name, **args):
    reply = await server.mcp.call_tool(name, args)
    assert not reply.is_error, reply.content
    return json.loads(reply.content[0].text)


def test_missing_tasks_does_not_create_storage(env):
    assert not main_tasks.rebuild(env)["tasks"]
    assert not (env.home / "tasks").exists()


@pytest.mark.parametrize("case", ["missing_meta", "bad_json", "missing_parent", "cycle"])
def test_broken_records_do_not_hide_healthy_tasks(env, case):
    record(env, FIRST, role="lead")
    if case == "cycle":
        record(env, SECOND, continue_of=CHILD)
        record(env, CHILD, continue_of=SECOND)
    elif case == "missing_parent":
        record(env, CHILD, parent_id=SECOND)
    else:
        meta = record(env, CHILD) / "meta.json"
        if case == "missing_meta":
            meta.unlink()
        else:
            meta.write_text("{")
    before = snapshot(env.home)
    index = main_tasks.rebuild(env)
    assert [row["main_id"] for row in index["tasks"]] == [FIRST]
    assert {e["task_id"] for e in index["exceptions"]} == ({SECOND, CHILD} if case == "cycle" else {CHILD})
    assert snapshot(env.home) == before


async def test_legacy_read_paths_agree_without_writing(env, client):
    record(env, FIRST, role="lead")
    record(env, CHILD, parent_id=FIRST)
    before = snapshot(env.home)
    row, = main_tasks.rebuild(env)["tasks"]
    assert row["main_id"] == FIRST and row["unit_count"] == 1
    assert {t["task_id"] for t in client.get("/api/tasks").json()["tasks"]} == {FIRST, CHILD}
    assert client.get("/api/tasks/" + CHILD).json()["status"] == "succeeded"
    assert client.get("/api/main-tasks").json()["tasks"][0]["main_id"] == FIRST
    assert client.get("/api/main-tasks/" + FIRST).json()["current_id"] == FIRST
    assert client.get("/api/overview").json()["stats"]["days"] == 7
    assert (await call("get_task", task_id=CHILD))["status"] == "succeeded"
    assert snapshot(env.home) == before


@pytest.mark.parametrize("tool", ["get_task", "wait_task", "cancel_task"])
async def test_mcp_rejects_foreign_child(env, monkeypatch, tool):
    record(env, FIRST, role="lead")
    record(env, SECOND, role="lead")
    record(env, CHILD, parent_id=FIRST)
    before = snapshot(env.home)
    monkeypatch.setenv(hub.PARENT_ENV, SECOND)
    denied = await call(tool, task_id=CHILD)
    assert set(denied) == {"error"} and "主控只可查询自己的子任务" in denied["error"]
    assert snapshot(env.home) == before
    monkeypatch.setenv(hub.PARENT_ENV, FIRST)
    assert (await call("get_task", task_id=CHILD))["task_id"] == CHILD


@pytest.mark.parametrize("entry", ["http", "mcp"])
@pytest.mark.parametrize("prompt,expected", [("hello", "succeeded"), ("FAIL", "failed")])
async def test_round_trip_through_public_entries(env, client, entry, prompt, expected):
    body = dict(worker="dsh", prompt=prompt, cwd=str(env.allowed_roots[0]))
    if entry == "http":
        response = client.post("/api/tasks", json=body)
        assert response.status_code == 200, response.text
        task = response.json()
    else:
        task = await call("delegate_task", **body)
    assert task["worker"] == "dsh" and task["status"] == "running"
    tid = task["task_id"]
    assert hub.TASK_ID_RE.fullmatch(tid)
    final = await call("wait_task", task_id=tid, wait_s=10)
    detail = client.get("/api/tasks/" + tid)
    assert detail.status_code == 200
    for result in (final, detail.json(), await call("get_task", task_id=tid)):
        assert (result["task_id"], result["status"], result["worker"]) == (tid, expected, "dsh")


def test_http_cancellation(env, client):
    task = client.post("/api/tasks", json=dict(worker="dsh", prompt="SLEEP", cwd=str(env.allowed_roots[0]))).json()
    response = client.post(f"/api/tasks/{task['task_id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


async def test_invalid_id_error_shapes(client):
    assert client.get("/api/tasks/not-an-id").status_code == 400
    assert "非法的 task_id" in (await call("get_task", task_id="not-an-id"))["error"]


def test_legacy_detail_without_argv_is_read_only(env, client):
    path = record(env, FIRST) / "meta.json"
    meta = json.loads(path.read_text())
    del meta["argv"]
    path.write_text(json.dumps(meta))
    before = snapshot(env.home)
    response = client.get("/api/tasks/" + FIRST)
    assert response.status_code == 200
    assert response.json()["argv"] == []
    assert response.json()["status"] == "succeeded"
    assert snapshot(env.home) == before


def test_task_directory_link_is_excluded_from_both_lists(env, client, tmp_path):
    original = record(env, FIRST, role="lead")
    outside = tmp_path / "outside"
    original.rename(outside)
    original.symlink_to(outside, target_is_directory=True)
    record(env, SECOND, role="lead")
    before = snapshot(outside)
    with pytest.raises(hub.HubError):
        hub.task_path(FIRST, env)
    assert [r["task_id"] for r in client.get("/api/tasks").json()["tasks"]] == [SECOND]
    assert [r["main_id"] for r in client.get("/api/main-tasks").json()["tasks"]] == [SECOND]
    assert snapshot(outside) == before
