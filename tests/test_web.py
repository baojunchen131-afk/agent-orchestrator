import json
import stat
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agent_hub import config, web

FAKE = str(Path(__file__).with_name("fake_worker.py"))
PORT = 8765
TOKEN = "test-token-123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("AGENT_HUB_STEERING_FILE", str(tmp_path / "steering.md"))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(work))
    monkeypatch.setenv("AGENT_HUB_DSH_CMD", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("AGENT_HUB_WB_CMD", f"{sys.executable} {FAKE}")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return work


@pytest.fixture
def client(env):
    return TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}",
                      headers={"Authorization": f"Bearer {TOKEN}"})


def test_auth_required(client):
    anon = TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}")
    assert anon.get("/api/overview").status_code == 401
    assert anon.get("/api/overview", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert anon.get("/").status_code == 200  # 页面本身不含数据


def test_bad_host_rejected(client):
    assert client.get("/api/overview", headers={"Host": "evil.example:8765"}).status_code == 403


def test_dispatch_detail_log_and_list(client, env):
    r = client.post("/api/tasks", json={"worker": "dsh", "prompt": "hello web", "cwd": str(env)})
    assert r.status_code == 200, r.text
    task_id = r.json()["task_id"]
    for _ in range(50):
        d = client.get(f"/api/tasks/{task_id}").json()
        if d["status"] != "running":
            break
        time.sleep(0.2)
    assert d["status"] == "succeeded" and d["source"] == "web"
    log = client.get(f"/api/tasks/{task_id}/log", params={"stream": "stdout", "offset": 0}).json()
    assert "hello web" in log["data"] and log["offset"] == log["size"]
    tasks = client.get("/api/tasks", params={"q": "HELLO"}).json()["tasks"]
    assert [t["task_id"] for t in tasks] == [task_id]
    stats = client.get("/api/overview").json()["stats"]["workers"]["dsh"]
    assert stats["total"] == 1 and stats["success_rate"] == 1.0


def test_cancel_via_web(client, env):
    task_id = client.post("/api/tasks", json={"worker": "dsh", "prompt": "SLEEP", "cwd": str(env)}).json()["task_id"]
    assert client.post(f"/api/tasks/{task_id}/cancel").json()["status"] == "cancelled"


def test_config_change_takes_effect_immediately(client, env, tmp_path):
    # 网页把并发上限改成 1，不重启任何进程，下一次派发就受新上限约束
    r = client.put("/api/config", json={"max_running": 1})
    assert r.status_code == 200, r.text
    assert r.json()["fields"]["max_running"] == {"value": 1, "source": "config_file", "label": "dsh / WorkBuddy 同时运行任务上限", "type": "int"}
    first = client.post("/api/tasks", json={"worker": "dsh", "prompt": "SLEEP", "cwd": str(env)}).json()["task_id"]
    second = client.post("/api/tasks", json={"worker": "dsh", "prompt": "SLEEP", "cwd": str(env)})
    assert second.status_code == 400 and "上限" in second.json()["error"]
    client.post(f"/api/tasks/{first}/cancel")

    # 网页覆盖了环境变量里的 allowed_roots；恢复（null）后回到环境变量的值
    other = tmp_path / "other"
    other.mkdir()
    client.put("/api/config", json={"allowed_roots": [str(other)]})
    assert config.load_settings().allowed_roots == (other.resolve(),)
    assert client.post("/api/tasks", json={"worker": "dsh", "prompt": "x", "cwd": str(env)}).status_code == 400
    client.put("/api/config", json={"allowed_roots": None})
    assert config.load_settings().allowed_roots == (env.resolve(),)
    assert stat.S_IMODE(config.config_file().stat().st_mode) == 0o600


@pytest.mark.parametrize("body", [
    {"max_running": 0},
    {"default_timeout_s": "abc"},
    {"wb_permission_mode": "yolo"},
    {"wb_model": "glm 5; rm -rf"},
    {"dsh_model": "qwen4-max"},
    {"dsh_model": "a/b/c"},
    {"kiro_write_scope": "everything"},
    {"kiro_workspace": "relative"},
    {"read_only_roots": ["relative"]},
    {"protected_roots": ["relative"]},
    {"allow_workspace_target": "maybe"},
    {"allowed_roots": ["/"]},
    {"allowed_roots": ["relative/path"]},
    {"dsh_cmd": "/no/such/binary"},
    {"unknown_field": 1},
    {"default_timeout_s": 9000, "max_timeout_s": 100},
])
def test_invalid_config_rejected(client, body):
    before = config.config_file().read_text() if config.config_file().exists() else None
    r = client.put("/api/config", json=body)
    assert r.status_code == 400, r.text
    after = config.config_file().read_text() if config.config_file().exists() else None
    assert before == after


def test_secret_write_only_and_injected_into_worker(client, env, tmp_path):
    assert client.put("/api/secrets/DEEPSEEK_API_KEY", json={"value": "sk-secret-xyz"}).status_code == 200
    cfg = client.get("/api/config").json()
    assert cfg["secrets"]["DEEPSEEK_API_KEY"] == "env_file"
    assert "sk-secret-xyz" not in json.dumps(cfg)
    assert "sk-secret-xyz" not in json.dumps(client.get("/api/overview").json())
    env_file = Path(cfg["files"]["env"])
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    # 密钥进入 worker 环境，但不写进任务目录
    assert config.load_settings().extra_env == {"DEEPSEEK_API_KEY": "sk-secret-xyz"}
    task_id = client.post("/api/tasks", json={"worker": "dsh", "prompt": "hi", "cwd": str(env)}).json()["task_id"]
    task_dir = config.home_dir() / "tasks" / task_id
    time.sleep(1)
    assert all("sk-secret-xyz" not in f.read_text(errors="ignore") for f in task_dir.iterdir() if f.is_file())
    assert client.delete("/api/secrets/DEEPSEEK_API_KEY").json()["secrets"]["DEEPSEEK_API_KEY"] == "missing"
    assert client.put("/api/secrets/OTHER", json={"value": "x"}).status_code == 400


def test_steering_roundtrip(client):
    assert client.put("/api/steering", json={"content": "# 规则\n派给 dsh"}).status_code == 200
    assert client.get("/api/steering").json()["content"] == "# 规则\n派给 dsh"
    assert client.put("/api/steering", json={"content": 1}).status_code == 400


def test_invalid_task_id_and_params(client):
    assert client.get("/api/tasks/..%2F..%2Fetc").status_code in (400, 404)
    assert client.get("/api/tasks", params={"status": "bogus"}).status_code == 400
    assert client.post("/api/tasks", content="x", headers={"Content-Type": "text/plain"}).status_code == 400


def test_workdirs_dropdown(client, env):
    (env / "proj-a").mkdir()
    (env / ".hidden").mkdir()
    d = {x["name"]: x for x in client.get("/api/workdirs").json()["dirs"]}
    assert "proj-a" in d and d["proj-a"]["usable"] and not d["proj-a"]["git"]
    assert ".hidden" not in d
    assert client.get("/api/workdirs", params={"worker": "nope"}).status_code == 400
