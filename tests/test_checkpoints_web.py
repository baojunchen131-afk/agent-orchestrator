import types

import pytest
from starlette.testclient import TestClient

from agent_hub import hub, web

PORT = 8765
TOKEN = "test-token-123"
BASE = "/api/main-tasks/m1/checkpoints/t1"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("AGENT_HUB_STEERING_FILE", str(tmp_path / "steering.md"))
    calls = []
    out = tmp_path / "home" / "restores" / "r1"

    def preview(settings, main_id, task_id):
        calls.append(("preview", main_id, task_id))
        if task_id == "gone":
            raise hub.HubError("恢复点不存在")
        return {"token": "tok", "files": ["a.py", "src/b.js"], "total": 2, "stage": "执行", "branch": "agent/x"}

    def restore(settings, main_id, task_id, token):
        calls.append(("restore", main_id, task_id, token))
        if token != "tok":
            raise hub.HubError("预览已过期，请重新预览")
        return {"path": str(out)}

    monkeypatch.setattr(web, "_checkpoints", lambda: types.SimpleNamespace(preview=preview, restore=restore))
    client = TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}",
                        headers={"Authorization": f"Bearer {TOKEN}"})
    return client, calls, out


def test_requires_auth_and_host(fake):
    client, calls, _ = fake
    anon = TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}")
    assert anon.post(BASE + "/preview", json={}).status_code == 401
    assert anon.post(BASE + "/restore", json={"token": "tok", "confirm": True}).status_code == 401
    assert client.post(BASE + "/preview", json={}, headers={"Host": "evil:1"}).status_code == 403
    assert client.get(BASE + "/preview").status_code == 405
    assert calls == []


def test_preview_shape(fake):
    client, calls, _ = fake
    r = client.post(BASE + "/preview", json={})
    assert r.status_code == 200, r.text
    assert r.json() == {"token": "tok", "files": ["a.py", "src/b.js"], "total": 2, "stage": "执行", "branch": "agent/x"}
    assert calls == [("preview", "m1", "t1")]


def test_preview_rejects_body_and_bad_content_type(fake):
    client, calls, _ = fake
    assert client.post(BASE + "/preview", json={"x": 1}).status_code == 400
    assert client.post(BASE + "/preview", content=b"{}", headers={"Content-Type": "text/plain"}).status_code == 400
    assert client.post(BASE + "/preview", json=[]).status_code == 400
    assert calls == []


def test_preview_hub_error(fake):
    client, _, _ = fake
    r = client.post("/api/main-tasks/m1/checkpoints/gone/preview", json={})
    assert r.status_code == 400 and "不存在" in r.json()["error"]


@pytest.mark.parametrize("body", [{"token": "tok"}, {"token": "tok", "confirm": "true"}, {"token": "tok", "confirm": 1},
                                  {"token": "tok", "confirm": False}, {"confirm": True}, {"token": "", "confirm": True},
                                  {"token": 5, "confirm": True}])
def test_restore_requires_explicit_confirm_and_token(fake, body):
    client, calls, _ = fake
    assert client.post(BASE + "/restore", json=body).status_code == 400
    assert calls == []


def test_restore_ok_and_expired(fake):
    client, calls, out = fake
    r = client.post(BASE + "/restore", json={"token": "tok", "confirm": True})
    assert r.status_code == 200 and r.json() == {"path": str(out)}
    assert calls[-1] == ("restore", "m1", "t1", "tok")
    r = client.post(BASE + "/restore", json={"token": "old", "confirm": True})
    assert r.status_code == 400 and "过期" in r.json()["error"]


def test_rejects_dot_ids(fake):
    client, calls, _ = fake
    assert client.post("/api/main-tasks/m1/checkpoints/../preview", json={}).status_code in (400, 404)
    assert client.post("/api/main-tasks/m1/checkpoints/a..b/preview", json={}).status_code == 400
    assert calls == []
