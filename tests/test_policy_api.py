import json
import threading

import pytest
from starlette.testclient import TestClient

from agent_hub import budgets, config, policy_api, routing, web

PORT = 8765
TOKEN = "test-token-123"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_HUB_ENV_FILE", str(tmp_path / "secrets.env"))
    monkeypatch.setenv("AGENT_HUB_STEERING_FILE", str(tmp_path / "steering.md"))
    monkeypatch.setenv("AGENT_HUB_ALLOWED_ROOTS", str(tmp_path))
    return TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}",
                      headers={"Authorization": f"Bearer {TOKEN}"})


def home():
    return config.load_settings().home


def test_auth_and_kind(client):
    anon = TestClient(web.create_app(TOKEN, PORT), base_url=f"http://127.0.0.1:{PORT}")
    assert anon.get("/api/policies/routing").status_code == 401
    assert anon.put("/api/policies/routing", json={"value": {}, "revision": "absent"}).status_code == 401
    assert client.get("/api/policies/routing", headers={"Host": "evil:1"}).status_code == 403
    assert client.get("/api/policies/secrets").status_code == 400
    assert client.put("/api/policies/..%2Fconfig", json={"value": {}, "revision": "absent"}).status_code in (400, 404)


@pytest.mark.parametrize("kind", ["routing", "budgets"])
def test_missing_returns_empty(client, kind):
    r = client.get(f"/api/policies/{kind}")
    assert r.status_code == 200 and r.json() == {"value": {}, "revision": "absent"}


def test_routing_roundtrip_takes_effect(client):
    value = {"code_order": ["codex", "kiro"], "weights": {"kiro": 3}}
    r = client.put("/api/policies/routing", json={"value": value, "revision": "absent"})
    assert r.status_code == 200, r.text
    rev = r.json()["revision"]
    assert r.json()["value"] == value and rev != "absent"
    assert routing.load_config(config.load_settings()) == value
    assert client.get("/api/policies/routing").json() == {"value": value, "revision": rev}
    r2 = client.put("/api/policies/routing", json={"value": {"general_order": ["dsh"]}, "revision": rev})
    assert r2.status_code == 200 and r2.json()["revision"] != rev


def test_budgets_roundtrip_takes_effect(client, tmp_path):
    proj = str(tmp_path / "proj")
    value = {"default": {"max_children": 5, "max_per_worker": {"codex": 2}},
             "projects": {proj: {"max_children": None, "max_autofix": 1}}}
    r = client.put("/api/policies/budgets", json={"value": value, "revision": "absent"})
    assert r.status_code == 200, r.text
    snap = budgets.snapshot(home(), tmp_path / "proj")["limits"]
    assert snap == {"max_per_worker": {"codex": 2}, "max_autofix": 1}
    assert budgets.snapshot(home(), tmp_path / "x")["limits"]["max_children"] == 5


@pytest.mark.parametrize("kind,value", [
    ("routing", {"code_order": ["nobody"]}),
    ("routing", {"code_order": []}),
    ("routing", {"code_order": ["kiro", "kiro"]}),
    ("routing", {"controller_order": ["dsh"]}),
    ("routing", {"weights": {"kiro": 0}}),
    ("routing", {"weights": {"kiro": True}}),
    ("routing", {"extra": 1}),
    ("budgets", {"default": {"max_children": -1}}),
    ("budgets", {"default": {"bogus": 1}}),
    ("budgets", {"default": {"max_per_worker": {"nobody": 1}}}),
    ("budgets", {"projects": {"relative/p": {}}}),
    ("budgets", {"projects": {"/a/../b": {}}}),
    ("budgets", {"projects": {"/a/b/": {}}}),
    ("budgets", {"projects": {"/ok": {}, "/bad": {"max_parallel": "2"}}}),
    ("budgets", {"projects": []}),
    ("budgets", {"other": {}}),
])
def test_invalid_rejected_without_overwrite(client, kind, value):
    good = {"routing": {"code_order": ["kiro"]}, "budgets": {"default": {"max_children": 3}}}[kind]
    rev = client.put(f"/api/policies/{kind}", json={"value": good, "revision": "absent"}).json()["revision"]
    before = (home() / f"{kind}.json").read_bytes()
    r = client.put(f"/api/policies/{kind}", json={"value": value, "revision": rev})
    assert r.status_code == 400 and r.json()["error"]
    assert (home() / f"{kind}.json").read_bytes() == before


@pytest.mark.parametrize("body", [{"value": {}}, {"revision": "absent"}, {"value": [], "revision": "absent"},
                                  {"value": {}, "revision": 1}, {"value": {}, "revision": "absent", "x": 1}])
def test_bad_body(client, body):
    assert client.put("/api/policies/routing", json=body).status_code == 400
    assert not (home() / "routing.json").exists()


def test_stale_revision_conflict(client):
    first = client.put("/api/policies/routing", json={"value": {"code_order": ["kiro"]}, "revision": "absent"})
    before = (home() / "routing.json").read_bytes()
    stale = client.put("/api/policies/routing", json={"value": {"code_order": ["dsh"]}, "revision": "absent"})
    assert stale.status_code == 409
    assert (home() / "routing.json").read_bytes() == before
    # 外部手改文件后，旧 revision 同样失效
    (home() / "routing.json").write_text('{"code_order": ["codex"]}')
    r = client.put("/api/policies/routing", json={"value": {}, "revision": first.json()["revision"]})
    assert r.status_code == 409


def test_concurrent_writes_only_one_wins(client):
    settings = config.load_settings()
    results = []

    def worker(i):
        try:
            policy_api.put(settings, "budgets", {"value": {"default": {"max_children": i}}, "revision": "absent"})
            results.append(i)
        except policy_api.ConflictError:
            pass

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 1
    assert json.loads((home() / "budgets.json").read_text())["default"]["max_children"] == results[0]
    assert not list(home().glob("*.tmp"))


def test_existing_invalid_file_reports_error_but_can_be_replaced(client):
    home().mkdir(parents=True, exist_ok=True)
    (home() / "routing.json").write_text("{broken")
    assert client.get("/api/policies/routing").status_code == 400
    rev = policy_api._revision((home() / "routing.json").read_bytes())
    r = client.put("/api/policies/routing", json={"value": {"code_order": ["kiro"]}, "revision": rev})
    assert r.status_code == 200


def test_no_secrets_exposed(client):
    client.put("/api/secrets/DEEPSEEK_API_KEY", json={"value": "sk-secret-xyz"})
    client.put("/api/policies/routing", json={"value": {"code_order": ["kiro"]}, "revision": "absent"})
    for kind in ("routing", "budgets"):
        assert "sk-secret-xyz" not in client.get(f"/api/policies/{kind}").text
