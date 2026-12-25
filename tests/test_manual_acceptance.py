"""Plan3 C5：人工补验收与批量归档。人工确认与自动验收分开记录，不改测试和审查结论；归档只改展示状态。"""
import json

from starlette.testclient import TestClient

from agent_hub import web

KEY = lambda i: f"20261225-1100{i:02d}-kiro-{i:06d}"  # noqa: E731


def record(home, i, role="lead", result=None, **meta):
    d = home / "tasks" / KEY(i)
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"worker": "kiro", "role": role, "prompt": "p", "cwd": "/w", "created_at": i, **meta}))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", **(result or {})}))
    return d


def client(tmp_path, monkeypatch):
    work = tmp_path / "w"
    work.mkdir()
    for k, v in {"AGENT_HUB_HOME": tmp_path / "home", "AGENT_HUB_ENV_FILE": tmp_path / "n", "AGENT_HUB_ALLOWED_ROOTS": work}.items():
        monkeypatch.setenv(k, str(v))
    return TestClient(web.create_app("t", 8765), base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer t"})


def test_manual_acceptance_is_separate_and_versioned(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    home = tmp_path / "home"
    lead = record(home, 1, result={"review_skipped": "没有代码改动"})
    before = (lead / "result.json").read_bytes()
    row = c.get(f"/api/main-tasks/{KEY(1)}").json()
    assert row["state"] == "unverified"
    body = dict(note="已人工核对输出", evidence="对照需求逐项检查", skipped=["独立审查"], request_id="r1")
    assert c.post(f"/api/main-tasks/{KEY(1)}/acceptance", json=dict(body, skipped=["随便"])).status_code == 400
    assert c.post(f"/api/main-tasks/{KEY(1)}/acceptance", json=dict(body, evidence="")).status_code == 400
    e = c.post(f"/api/main-tasks/{KEY(1)}/acceptance", json=body).json()["entry"]
    assert e["current_id"] == KEY(1) and e["skipped"] == ["独立审查"]
    assert c.post(f"/api/main-tasks/{KEY(1)}/acceptance", json=body).json()["entry"]["at"] == e["at"]  # 幂等
    row = c.get(f"/api/main-tasks/{KEY(1)}").json()
    assert row["state"] == "completed" and row["acceptance_mode"] == "manual"
    assert row["delivery"] != "passed" and (lead / "result.json").read_bytes() == before  # 不改原始结果
    record(home, 2, continue_of=KEY(1), agent_root=KEY(1), result={"review_skipped": "没有代码改动"})
    assert c.get(f"/api/main-tasks/{KEY(1)}").json()["state"] == "unverified"  # 新的执行后旧确认失效
    assert len(c.get(f"/api/main-tasks/{KEY(1)}/acceptance").json()["history"]) == 1


def test_batch_archive_and_restore(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    home = tmp_path / "home"
    for i in (1, 2):
        record(home, i, "worker", worker="dsh")
    r = c.post("/api/main-tasks/archive", json={"main_ids": [KEY(1), KEY(2), "20261225-000000-kiro-ffffff"], "archived": True}).json()
    assert [x.get("archived") for x in r["results"][:2]] == [True, True] and "error" in r["results"][2]
    assert c.get("/api/main-tasks?scope=archived").json()["total"] == 2
    assert all((home / "tasks" / KEY(i)).exists() for i in (1, 2))  # 归档不删除执行记录
    c.post("/api/main-tasks/archive", json={"main_ids": [KEY(1), KEY(2)], "archived": False})
    assert c.get("/api/main-tasks?scope=archived").json()["total"] == 0
