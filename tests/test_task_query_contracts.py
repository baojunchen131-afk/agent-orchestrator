"""A3 查询服务与归属契约：查询无写入、跨任务拒绝、移交、归档可逆、重试不重复统计。"""
import json
import time

import pytest

from starlette.testclient import TestClient

from agent_hub import config, hub, main_detail, main_tasks, plan, web
from agent_hub.errors import HubError
from agent_hub.tasks import ownership, query

LEAD = "20261222-100000-kiro-aaaaaa"
NEXT = "20261222-100500-kiro-bbbbbb"
CHILD = "20261222-100100-dsh-cccccc"
RETRY = "20261222-100200-dsh-dddddd"
REVIEW = "20261222-100300-claude-eeeeee"
OTHER = "20261222-100400-kiro-ffffff"


@pytest.fixture
def env(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    for key in ("HOME", "ENV_FILE", "STEERING_FILE", "ALLOWED_ROOTS"):
        monkeypatch.setenv("AGENT_HUB_" + key, str(work if key == "ALLOWED_ROOTS" else tmp_path / key))
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    settings = config.load_settings()
    (settings.home / "tasks").mkdir(parents=True)
    return settings


def record(env, tid, result=None, stdout="", **fields):
    folder = env.home / "tasks" / tid
    folder.mkdir()
    now = time.time()
    meta = dict(id=tid, worker=tid.split("-")[2], cwd=str(env.allowed_roots[0]), prompt=f"任务 {tid}",
                created_at=now - 60, argv=["fake"], timeout_s=60, **fields)
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False))
    if result is not False:
        (folder / "result.json").write_text(json.dumps(result or dict(status="succeeded", finished_at=now, duration_s=1)))
    (folder / "stdout.log").write_text(stdout, encoding="utf-8")
    (folder / "stderr.log").write_text("err\n", encoding="utf-8")
    return folder


def chain(env):
    """主控 + 失败子任务 + 重试 + 审查 + 续跑主控（续跑接管子任务）。"""
    record(env, LEAD, role="lead", agent_root=LEAD, review_id=REVIEW,
           stdout="完成\n## 需要用户决定的事项\n- 退款是否单列\n")
    record(env, CHILD, dict(status="failed", finished_at=time.time(), duration_s=1),
           role="worker", parent_id=LEAD, budget_root=LEAD)
    record(env, RETRY, role="worker", parent_id=LEAD, budget_root=LEAD, retry_of=CHILD)
    record(env, REVIEW, role="review", review_of=LEAD, review_root=LEAD)
    record(env, NEXT, role="lead", agent_root=LEAD, continue_of=LEAD, adopts=LEAD)
    (env.home / "tasks" / LEAD / ownership.HANDOVER).write_text(NEXT)


def snapshot(home):
    """整个数据目录（含 tasks/<链>/plan/ 与 patrol/）的文件内容、修改时间和目录清单。"""
    files = {p.relative_to(home): (p.stat().st_mtime_ns, p.read_bytes()) for p in home.rglob("*") if p.is_file()}
    dirs = {p.relative_to(home): p.stat().st_mtime_ns for p in home.rglob("*") if p.is_dir()}
    return files, dirs


def test_queries_do_not_write(env):
    chain(env)
    before = snapshot(env.home)
    for tid in (LEAD, NEXT, CHILD, RETRY, REVIEW):
        info = hub.get(tid, env)
        hub.detail(tid, env)
        hub.read_log(tid, "stdout", 0, env)
        hub.read_log(tid, "stderr", 0, env)
        hub.human_items(tid, info, env)
        hub.chain_human_items(tid, info, env)
    hub.list_tasks(env, limit=50)
    hub.list_tasks(env, q="任务")
    hub.stats(env)
    main_tasks.query(env)
    assert snapshot(env.home) == before


def test_hub_and_query_agree(env):
    chain(env)
    root = env.home / "tasks"
    for tid in (LEAD, NEXT, CHILD, REVIEW):
        assert hub.get(tid, env) == query.get(tid, root / tid, root)
    assert hub.list_tasks(env, limit=50) == query.list_tasks(root, 50)
    assert hub.stats(env) == query.stats(env, 7)
    assert hub.HubError is HubError and hub.HANDOVER == ownership.HANDOVER


def test_handover_moves_ownership(env):
    chain(env)
    root = env.home / "tasks"
    assert ownership.child_owner(json.loads((root / CHILD / "meta.json").read_text()), root) == NEXT
    assert set(hub.owned_children(NEXT, root)) == {CHILD, RETRY}
    assert hub.owned_children(LEAD, root) == {}
    assert hub.check_owner(CHILD, NEXT, env)["id"] == CHILD
    with pytest.raises(HubError, match="主控只可查询自己的子任务"):
        hub.check_owner(CHILD, LEAD, env)
    with pytest.raises(HubError, match="主控只可查询自己的子任务"):
        hub.check_owner(CHILD, OTHER, env)
    assert hub.detail(LEAD, env)["handed_over_to"] == NEXT


def test_handover_without_adopts_is_ignored(env):
    chain(env)
    root = env.home / "tasks"
    meta = json.loads((root / NEXT / "meta.json").read_text())
    meta["adopts"] = None
    (root / NEXT / "meta.json").write_text(json.dumps(meta))
    assert hub._handover_target(root / LEAD) is None
    assert hub.check_owner(CHILD, LEAD, env)["id"] == CHILD
    (root / LEAD / ownership.HANDOVER).write_text("../" + OTHER)
    assert hub._handover_target(root / LEAD) is None


def test_session_free_rules(env):
    record(env, LEAD, False, role="lead", agent_root=LEAD, kiro_session_id="s1")
    (env.home / "tasks" / LEAD / "runner.pid").write_text("999999999")
    running = {"status": "running"}
    root = env.home / "tasks"
    status = lambda d: running if d.name == LEAD else {"status": "succeeded"}
    for info in ({"session_id": "s1"}, {"agent_root": LEAD}, {"task_id": LEAD}):
        with pytest.raises(HubError, match="正在运行"):
            ownership.check_session_free("kiro", info, root, status)
    ownership.check_session_free("codex", {"session_id": "s1"}, root, status)
    ownership.check_session_free("kiro", {"session_id": "s2", "agent_root": OTHER}, root, lambda d: {"status": "succeeded"})


def test_archive_is_reversible(env):
    chain(env)
    record(env, OTHER, role="lead", agent_root=OTHER)
    before = main_tasks.query(env)
    stats = hub.stats(env)
    main_id = main_tasks.identity({**json.loads((env.home / "tasks" / OTHER / "meta.json").read_text())}, env.home / "tasks")["main_id"]
    main_tasks.set_archived(env, main_id, True)
    assert main_tasks.query(env) != before
    main_tasks.set_archived(env, main_id, False)
    assert main_tasks.query(env) == before
    assert hub.stats(env) == stats


def test_continued_chain_counts_one_delivery(env):
    chain(env)
    kiro = hub.stats(env)["workers"]["kiro"]
    dsh = hub.stats(env)["workers"]["dsh"]
    assert kiro["total"] == 2 and kiro["deliveries"] == 1
    assert dsh["total"] == 2 and dsh["failed"] == 1 and dsh["succeeded"] == 1


def test_cross_task_link_rejected(env, tmp_path):
    chain(env)
    (env.home / "tasks" / "20261222-100600-kiro-999999").symlink_to(env.home / "tasks" / LEAD)
    with pytest.raises(HubError):
        hub.get("20261222-100600-kiro-999999", env)
    with pytest.raises(HubError):
        hub.read_log("../" + LEAD, "stdout", 0, env)


def _read_everything(env, client=None):
    for tid in (LEAD, NEXT, CHILD, RETRY, REVIEW):
        info = hub.get(tid, env)
        hub.detail(tid, env)
        for stream in ("stdout", "stderr"):
            hub.read_log(tid, stream, 0, env)
        hub.chain_human_items(tid, info, env)
    hub.list_tasks(env, limit=50)
    hub.stats(env)
    rows = main_tasks.query(env)
    for row in rows["tasks"]:
        main_detail.build(env, row["main_id"])
    if client:
        for url in ("/api/tasks", f"/api/tasks/{LEAD}", f"/api/tasks/{NEXT}", f"/api/tasks/{LEAD}/log?stream=stdout",
                    "/api/main-tasks", f"/api/main-tasks/{LEAD}", f"/api/main-tasks/{LEAD}/events",
                    "/api/decisions", "/api/overview", f"/api/main-tasks/{LEAD}/changes"):
            assert client.get(url).status_code == 200, url


@pytest.mark.parametrize("damage", ["none", "stale", "plan-json", "plan-md", "patrol"])
def test_queries_never_touch_task_directories(env, damage):
    """A3.1：查询不得创建、更新、重命名或修复任何文件，计划与巡检目录也不例外。"""
    chain(env)
    root = env.home / "tasks"
    plan.update(root, LEAD)
    folder = root / LEAD / "plan"
    (root / LEAD / "patrol").mkdir()
    (root / LEAD / "patrol" / "patrol.json").write_text("{broken" if damage == "patrol" else "{}")
    if damage == "stale":  # 记录在上次刷新后变化
        (root / CHILD / "result.json").write_text(json.dumps(dict(status="succeeded", finished_at=1, duration_s=1)))
    elif damage == "plan-json":
        (folder / "plan.json").write_text("{not json")
    elif damage == "plan-md":
        (folder / "PLAN.md").write_text("broken")
    with TestClient(web.create_app("tok", 8767), base_url="http://127.0.0.1:8767",
                    headers={"Authorization": "Bearer tok"}) as client:
        before = snapshot(env.home)
        _read_everything(env, client)
        assert snapshot(env.home) == before
    data = hub.detail(LEAD, env)["plan"]
    if damage in ("plan-json", "plan-md"):
        assert data["damaged"] == ["plan.json" if damage == "plan-json" else "PLAN.md"] and data["pending_refresh"]
    elif damage == "stale":
        assert data["pending_refresh"] and "damaged" not in data
    else:
        assert "pending_refresh" not in data


def test_plan_refresh_is_explicit(env):
    chain(env)
    root = env.home / "tasks"
    assert "error" not in hub.detail(LEAD, env)["plan"] and not (root / LEAD / "plan").exists()
    plan.update(root, LEAD)
    (root / LEAD / "plan" / "plan.json").write_text("{not json")
    hub.refresh_plan(LEAD, None, env)
    folder = root / LEAD / "plan"
    assert list(folder.glob("plan.json.corrupt-*")) and "damaged" not in hub.detail(LEAD, env)["plan"]


def test_plan_refresh_endpoint(env):
    chain(env)
    root = env.home / "tasks"
    with TestClient(web.create_app("tok", 8767), base_url="http://127.0.0.1:8767",
                    headers={"Authorization": "Bearer tok"}) as client:
        assert client.get(f"/api/tasks/{LEAD}").json()["plan"]["pending_refresh"]
        reply = client.post(f"/api/tasks/{CHILD}/plan/refresh")
        assert reply.status_code == 200 and reply.json()["chain"] == LEAD and reply.json()["revision"] == 1
        assert (root / LEAD / "plan" / "plan.json").exists()
        assert "pending_refresh" not in client.get(f"/api/tasks/{LEAD}").json()["plan"]
        record(env, OTHER.replace("kiro", "dsh"))
        assert client.post(f"/api/tasks/{OTHER.replace('kiro', 'dsh')}/plan/refresh").status_code == 400
