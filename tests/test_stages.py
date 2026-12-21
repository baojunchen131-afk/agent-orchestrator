"""双阶段模式：只读规划者 → Hub 启动监工 → 执行者 → 裁判。全部使用假 CLI，不调用模型。"""
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub import hub, routing, stages
from agent_hub.config import Settings

TESTS = Path(__file__).parent
FAKE = str(TESTS / "fake_worker.py")
CODEX = [sys.executable, str(TESTS / "fake_codex.py")]
CLAUDE = [sys.executable, str(TESTS / "fake_claude.py")]
KIRO = [sys.executable, str(TESTS / "fake_kiro.py")]


@pytest.fixture
def s(tmp_path, monkeypatch):
    work = (tmp_path / "work").resolve()
    work.mkdir()
    ws = tmp_path / "ws"
    (ws / ".kiro/agents").mkdir(parents=True)
    (ws / ".kiro/agents/orchestrator.json").write_text("{}")
    settings = Settings(home=tmp_path / "home", allowed_roots=(work,), kiro_cmd=KIRO, kiro_workspace=ws,
                        dsh_cmd=[sys.executable, FAKE], wb_cmd=[sys.executable, FAKE], codex_cmd=CODEX,
                        claude_cmd=CLAUDE, kiro_sandbox=False, max_kiro_running=1, max_running=4)
    # 规划者的 runner 用 load_settings() 启动监工；用环境变量传入同一套假命令
    for key, value in {"HOME": str(settings.home), "ALLOWED_ROOTS": str(work), "KIRO_CMD": " ".join(KIRO),
                       "KIRO_WORKSPACE": str(ws), "CODEX_CMD": " ".join(CODEX), "CLAUDE_CMD": " ".join(CLAUDE),
                       "DSH_CMD": f"{sys.executable} {FAKE}", "KIRO_SANDBOX": "false", "MAX_KIRO_RUNNING": "1",
                       "ENV_FILE": "/nonexistent", "REVIEW_MODE": "changed"}.items():
        monkeypatch.setenv("AGENT_HUB_" + key, value)
    monkeypatch.delenv(hub.PARENT_ENV, raising=False)
    monkeypatch.setenv("FAKE_HUB_HOME", str(settings.home))
    monkeypatch.setenv("FAKE_HUB_WORK", str(work))
    monkeypatch.setenv("FAKE_WORKER", FAKE)
    return settings


def _git(path):
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    (Path(path) / "old.py").write_text("y = 2\n")
    subprocess.run(["git", "-C", str(path), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "init"], check=True)


async def finish(task_id, settings, rounds=12):
    for _ in range(rounds):
        info = await hub.wait(task_id, 5, settings)
        if info["status"] != "running":
            return info
    raise AssertionError("任务没有结束")


def _meta(task_id, settings):
    return json.loads((hub.task_path(task_id, settings) / "meta.json").read_text(encoding="utf-8"))


async def test_codex_plans_kiro_supervises_bailian_judges(s):
    work = s.allowed_roots[0]
    _git(work)
    t = hub.delegate("kiro", "WRITE 加一个文件", str(work), None, s, source="web", planner="codex",
                     reviewer="claude", preferred_worker="dsh")
    assert t["role"] == "planner" and t["worker"] == "codex"
    pmeta = _meta(t["task_id"], s)
    # 规划者只读、不挂 Hub 工具、不占 Git 写入互斥；参数里记下监工的配置
    assert pmeta["argv"][pmeta["argv"].index("--sandbox") + 1] == "read-only"
    assert not any("mcp_servers" in a for a in pmeta["argv"]) and pmeta["git_root"] is None
    assert pmeta["stage"] == {"worker": "kiro", "preferred_worker": "dsh", "reviewer": "claude", "economy": False,
                              "timeout_s": s.default_timeout_s, "route_reason": "手动选择"}
    assert "Agent Hub 规划者" in (hub.task_path(t["task_id"], s) / "stdin.txt").read_text()

    planned = await finish(t["task_id"], s)
    assert planned["status"] == "succeeded", planned
    assert planned["execution_plan"]["steps"][0]["acceptance"] == "pytest -q"
    sup = planned["supervisor_id"]
    assert planned["supervisor_worker"] == "kiro"
    smeta = _meta(sup, s)
    assert smeta["main_id"] == pmeta["main_id"] == t["task_id"]
    # 顺序：规划者退出后才创建监工；身份：Hub 启动、记录规划来源，prompt 仍是用户原任务
    assert smeta["created_at"] >= pmeta["created_at"] and smeta["source"] == "plan"
    assert (smeta["role"], smeta["planner"], smeta["planner_id"]) == ("lead", "codex", t["task_id"])
    assert smeta["prompt"] == "WRITE 加一个文件" and smeta["preferred_worker"] == "dsh"
    assert "Hub 已完成规划阶段" in smeta["argv"][-1] and "[S1] 实现" in smeta["argv"][-1]
    assert "用户指定执行者 dsh" in smeta["argv"][-1]

    # 用户没填清单：仍按计划冻结每步和全局验收，监工须逐项取证
    assert [i["id"] for i in smeta["acceptance"]["items"]] == ["P-S1", "P-G1"] and "hub_acceptance" in smeta["argv"][-1]

    done = await finish(sup, s)
    assert done["status"] == "succeeded" and done["review_worker"] == "claude"
    assert [(i["id"], i["passed"]) for i in done["acceptance"]["items"]] == [("P-S1", True), ("P-G1", True)]
    review = await finish(done["review_id"], s)
    assert review["verdict"]["verdict"] == "pass"
    assert "规划者" not in (hub.task_path(done["review_id"], s) / "stdin.txt").read_text()

    d = hub.detail(sup, s)
    assert d["planner_id"] == t["task_id"] and d["budget"]["input"] >= 30 and d["budget"]["dispatched"] == 0
    stage = d["plan"]["stage"]
    assert stage["planner_id"] == t["task_id"] and stage["status"] == "succeeded" and stage["steps"][0]["id"] == "S1"
    assert "## 规划阶段" in d["plan"]["markdown"]
    pd = hub.detail(t["task_id"], s)
    assert pd["role"] == "planner" and not pd["can_continue"]
    with pytest.raises(hub.HubError, match="规划任务只读"):
        hub.continue_task(t["task_id"], "x", None, s)
    # 续接监工时保留规划者，裁判仍排除规划者
    again = hub.continue_task(sup, "再改一点", None, s)
    assert (_meta(again["task_id"], s)["planner"], _meta(again["task_id"], s)["planner_id"]) == ("codex", t["task_id"])
    await finish(again["task_id"], s)


@pytest.mark.parametrize("prompt, error", [("BADPLAN", "可验证"), ("PLANFAIL", None)])
async def test_failed_or_unverifiable_plan_starts_no_supervisor(s, prompt, error):
    t = hub.delegate("kiro", prompt, str(s.allowed_roots[0]), None, s, source="web", planner="codex")
    r = await finish(t["task_id"], s)
    assert r["status"] == "failed" and "supervisor_id" not in r and r["supervisor_skipped"]
    if error:
        assert error in r["error"]
    assert [x["task_id"] for x in hub.list_tasks(s)] == [t["task_id"]]


async def test_bailian_planner_codex_supervisor(s, monkeypatch):
    work = s.allowed_roots[0]
    _git(work)
    monkeypatch.setenv("AGENT_HUB_REVIEW_MODE", "off")
    s2 = replace(s, review_mode="off")
    t = hub.delegate("codex-lead", "hello", str(work), None, s2, source="web", planner="claude-bailian")
    pmeta = _meta(t["task_id"], s2)
    assert pmeta["worker"] == "claude" and pmeta["role"] == "planner"
    assert "Write" not in pmeta["argv"] and "Edit" not in pmeta["argv"] and '{"mcpServers": {}}' in pmeta["argv"]
    r = await finish(t["task_id"], s2)
    assert r["status"] == "succeeded", r
    smeta = _meta(r["supervisor_id"], s2)
    assert smeta["worker"] == "codex" and smeta["role"] == "lead" and smeta["planner"] == "claude"
    assert [i["id"] for i in smeta["acceptance"]["items"]] == ["P-S1"]
    done = await finish(r["supervisor_id"], s2)
    assert done["status"] == "succeeded" and done["acceptance"]["items"][0]["passed"], done


async def test_role_conflicts_and_unavailable_roles(s):
    cwd = str(s.allowed_roots[0])
    with pytest.raises(hub.HubError, match="禁止自审"):
        hub.delegate("kiro", "x", cwd, None, s, source="web", planner="codex", reviewer="codex")
    with pytest.raises(hub.HubError, match="规划者 codex 不可用"):
        hub.delegate("kiro", "x", cwd, None, replace(s, codex_cmd=["/no/such/codex"]), source="web", planner="codex")
    with pytest.raises(hub.HubError, match="没有可用的规划者"):
        hub.delegate("kiro", "x", cwd, None, replace(s, codex_cmd=["/no/such"]), source="web",
                     planner="auto", reviewer="claude")
    with pytest.raises(hub.HubError, match="规划者只用于"):
        hub.delegate("dsh", "x", cwd, None, s, source="web", planner="codex")
    with pytest.raises(hub.HubError, match="规划者只用于"):
        hub.delegate("dsh", "x", cwd, None, s, source="mcp", planner="codex")
    with pytest.raises(hub.HubError, match="规划者只能是"):
        hub.delegate("kiro", "x", cwd, None, s, source="web", planner="kiro")
    with pytest.raises(hub.HubError, match="内部使用"):
        hub.delegate("kiro", "x", cwd, None, s, source="web", stage={"worker": "kiro"})
    # 自动规划避开指定的裁判
    t = hub.delegate("kiro", "x", cwd, None, s, source="web", planner="auto", reviewer="codex")
    assert t["worker"] == "claude" and t["role"] == "planner"
    await finish((await finish(t["task_id"], s))["supervisor_id"], s)
    # 自动裁判排除规划者和它的模型家族
    meta = {"worker": "kiro", "planner": "codex"}
    assert routing.reviewer(meta, s)[0] == "claude"
    with pytest.raises(ValueError):
        routing.reviewer(meta, replace(s, claude_cmd=["/no/such"]))


async def test_planner_takes_supervisor_slot_and_cancel_stops_handover(s):
    cwd = str(s.allowed_roots[0])
    t = hub.delegate("kiro", "x", cwd, None, s, source="web", planner="codex")
    with pytest.raises(hub.HubError, match="并发已达上限"):  # 规划者占用主控名额
        hub.delegate("kiro", "y", cwd, None, s, source="web")
    r = await finish(t["task_id"], s)
    await finish(r["supervisor_id"], s)
    # 规划任务取消后，Hub 不再启动监工
    (hub.task_path(t["task_id"], s) / "cancel_requested").touch()
    out = hub.start_supervisor(t["task_id"], r["execution_plan"], s)
    assert "已取消" in out["supervisor_error"]


async def test_legacy_single_stage_unchanged(s):
    cwd = str(s.allowed_roots[0])
    t = hub.delegate("kiro", "整理", cwd, None, s, source="web")
    meta = _meta(t["task_id"], s)
    assert t["role"] == "lead" and meta["planner"] is None and meta["planner_id"] is None and meta["stage"] is None
    assert "Hub 已完成规划阶段" not in meta["argv"][-1]
    assert "acceptance" not in meta and "hub_acceptance" not in meta["argv"][-1]  # 单阶段无清单兼容
    await finish(t["task_id"], s)
    d = hub.detail(t["task_id"], s)
    assert d["plan"]["stage"] is None and "## 规划阶段" not in d["plan"]["markdown"]
    # 旧记录没有 planner 字段时，裁判选择与之前一致
    assert routing.reviewer({"worker": "kiro"}, s)[0] == "claude"


def test_parse_plan_rules():
    ok, _ = stages.parse_plan('```json\n{"steps":[{"title":"a","acceptance":"pytest"},'
                              '{"id":"S2","title":"b","acceptance":"ls","depends_on":["S1"]}]}\n```')
    assert [x["id"] for x in ok["steps"]] == ["S1", "S2"] and ok["steps"][0]["owner"] == "auto"
    for bad in ("无计划", "```json\n{\"steps\": []}\n```", "```json\n{\"steps\":[{\"title\":\"a\"}]}\n```",
                '```json\n{"steps":[{"title":"a","acceptance":"x","depends_on":["S9"]}]}\n```',
                '```json\n{"steps":[{"title":"a","acceptance":"x"}],"acceptance":"pytest"}\n```'):
        assert stages.parse_plan(bad)[0] is None


async def test_web_api_accepts_planner(s, monkeypatch):
    from starlette.testclient import TestClient
    from agent_hub import web
    client = TestClient(web.create_app("tok", 8765), base_url="http://127.0.0.1:8765",
                        headers={"Authorization": "Bearer tok"})
    body = {"controller": "kiro", "planner": "codex", "reviewer": "claude-bailian", "cwd": str(s.allowed_roots[0]),
            "prompt": "x"}
    assert client.post("/api/tasks", json={**body, "planner": "kiro"}).status_code == 400
    r = client.post("/api/tasks", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "planner"
    d = client.get(f"/api/tasks/{r.json()['task_id']}").json()
    assert d["stage"]["worker"] == "kiro" and d["stage"]["reviewer"] == "claude"
    await finish((await finish(r.json()["task_id"], s))["supervisor_id"], s)


@pytest.mark.parametrize("judge", ["auto", "claude"])
def test_planned_worker_cannot_judge_own_work(s, judge):
    meta = {"worker": "kiro", "planner": "codex", "reviewer": judge}
    with pytest.raises(ValueError):
        routing.reviewer(meta, s, [{"worker": "claude"}])
    with pytest.raises(hub.HubError, match="审查模型"):
        hub.delegate("kiro", "x", str(s.allowed_roots[0]), None, s, source="web",
                     planner="codex", preferred_worker="claude", reviewer=judge)


async def test_planner_timeout_skips_supervisor(s):
    t = hub.delegate("kiro", "SLOWPLAN", str(s.allowed_roots[0]), 1, s, source="web", planner="codex")
    r = await finish(t["task_id"], s)
    assert r["status"] == "timeout" and "supervisor_id" not in r
    assert len(hub.list_tasks(s)) == 1


async def test_delivery_from_planner_to_recovered_copy(s):
    """跨模块验收。用独立 Git 仓库跑完整链，检查两个阶段、预览失效以及原项目保护。"""
    from starlette.testclient import TestClient
    from agent_hub import web

    work = s.allowed_roots[0]
    _git(work)
    s.home.mkdir(exist_ok=True)
    check = [sys.executable, "-B", "-c", "from new_file import x; assert x == 1"]
    (s.home / "projects.json").write_text(json.dumps({str(work): {"tests": [check]}}))
    mine = work / "用户笔记.txt"
    mine.write_text("派发前")
    main = hub.delegate("kiro", "WRITE 新文件", str(work), None, s, source="web",
                        planner="codex", reviewer="claude")["task_id"]
    planned = await finish(main, s)
    assert "final_snapshot" not in planned
    lead = planned["supervisor_id"]
    completed = await finish(lead, s)
    review = await finish(completed["review_id"], s)
    assert "final_snapshot" not in review and review["verdict"]["verdict"] == "pass"
    url = "/api/main-tasks/" + main
    with TestClient(web.create_app("test", 8765), base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer test"}) as client:
        detail = client.get(url).json()
        assert detail["report"]["completed"] and detail["report"]["metrics"]
        assert {pt["task_id"] for pt in detail["checkpoints"]} == {lead, lead + "-final"}
        for point in (lead, lead + "-final"):
            base = f"{url}/checkpoints/{point}"
            preview = client.post(base + "/preview", json={})
            assert preview.status_code == 200, preview.text
            data = {"token": preview.json()["token"], "confirm": True}
            mine.write_text("后续修改 " + point)
            subprocess.run(["git", "-C", str(work), "add", "--", mine.name], check=True)
            index = (work / ".git/index").read_bytes()
            assert client.post(base + "/restore", json=data).status_code in (400, 409)
            fresh = client.post(base + "/preview", json={}).json()
            assert mine.name in fresh["files"]
            data["token"] = fresh["token"]
            response = client.post(base + "/restore", json=data)
            assert response.status_code == 200, response.text
            copy = Path(response.json()["path"])
            assert copy.is_relative_to(s.home / "recovered")
            assert (copy / mine.name).read_text() == "派发前"
            assert (copy / "new_file.py").exists() == (point != lead)
            assert mine.read_text() == "后续修改 " + point
            assert (work / "new_file.py").exists()
            assert (work / ".git/index").read_bytes() == index


async def test_confirmed_change_reaches_next_round(s):
    import asyncio
    from agent_hub import changes, main_detail
    work = s.allowed_roots[0]
    _git(work)
    task = hub.delegate("kiro", "WAITDECISION", str(work), 60, s, source="web")
    tid = task["task_id"]
    c = changes.append_requirement(tid, "新增字段", "审计需要", s)
    changes.confirm_change(tid, c["id"], s)
    (work/"finish-decision").touch()
    await finish(tid,s)
    for _ in range(80):
        item = changes.list_changes(tid,s)[0]
        if item.get("delivery") != "queued":
            break
        await asyncio.sleep(.1)
    assert item["delivery"] == "dispatched", item
    new = item["successor"]
    assert "新增字段" in _meta(new,s)["requirement"]
    done = await finish(new,s)
    if done.get("review_id"):
        await finish(done["review_id"],s)
    assert main_detail.build(s,tid)["current_id"] == new
    changes.deliver(s,tid,tid)
    assert changes.list_changes(tid,s)[0]["successor"] == new


async def test_manual_switch_blocks_concurrent_and_stale(s):
    from agent_hub import manual, main_detail
    work = s.allowed_roots[0]
    _git(work)
    tid = hub.delegate("kiro", "只读", str(work), 60, s, source="web")["task_id"]
    done = await finish(tid,s)
    if done.get("review_id"):
        await finish(done["review_id"],s)
    manual.acquire(s,tid,tid)
    assert main_detail.build(s,tid)["manual"]
    with pytest.raises(hub.HubError,match="人工接管"):
        hub.delegate("kiro", "test",str(work),60,s,source="web")
    def act(op, **kwargs):
        return manual.action(s,tid,dict(action=op,owner=tid,confirm=True,worker="codex",**kwargs))
    preview = act("preview")
    (work/"mine").write_text("保留")
    with pytest.raises(hub.HubError,match="变动"):
        act("return",ticket=preview["ticket"])
    preview = act("preview")
    assert "mine" in preview["files"]
    new = act("return",ticket=preview["ticket"])["task_id"]
    assert _meta(new,s)["worker"]=="codex" and _meta(new,s)["main_id"]==tid
    assert _meta(new,s)["budget"]==_meta(tid,s)["budget"]
    assert not main_detail.build(s,tid)["manual"]
    with pytest.raises(hub.HubError):
        act("return",ticket=preview["ticket"])
    done = await finish(new,s)
    assert done["status"]=="succeeded",done
    if done.get("review_id"):
        await finish(done["review_id"],s)
    assert (work/"mine").read_text()=="保留"


async def test_manual_take_stops_running_lead_and_resumes_for_tests(s):
    import asyncio
    from agent_hub import manual
    work = s.allowed_roots[0]
    _git(work)
    s.home.mkdir(exist_ok=True)
    (s.home / "projects.json").write_text(json.dumps({str(work): {"tests": [
        [sys.executable, "-B", "-c", "from pathlib import Path; assert Path('note').read_text()=='user'"]
    ]}}))
    tid = hub.delegate("kiro", "WAITDECISION", str(work), 60, s, source="web", saver=True)["task_id"]
    for _ in range(50):
        if (s.home / "fake_kiro_sessions.json").exists():
            break
        await asyncio.sleep(.1)
    manual.acquire(s,tid,tid)
    assert hub._status(hub.task_path(tid,s))["status"] == "cancelled"
    (work/"note").write_text("user")
    (work/"finish-decision").touch()
    preview = manual.action(s,tid,dict(action="preview",owner=tid))
    body = dict(action="return",owner=tid,confirm=True,ticket=preview["ticket"])
    with pytest.raises(hub.HubError,match="模式"):
        manual.action(s,tid,dict(body,worker="codex"))
    result = manual.action(s,tid,dict(body,worker="kiro"))
    done = await finish(result["task_id"],s)
    assert done["validation"]=="passed", done
    await finish(done["review_id"],s)


async def test_change_and_manual_http_controls(s, monkeypatch):
    from starlette.testclient import TestClient
    from agent_hub import changes, web
    work = s.allowed_roots[0]
    _git(work)
    tid = hub.delegate("kiro","WAITDECISION",str(work),60,s,source="web")["task_id"]
    base = f"/api/main-tasks/{tid}"
    url = base + "/changes"
    client = TestClient(web.create_app("tok",8765),base_url="http://127.0.0.1:8765")
    body = dict(requirement_text="检查日志",reason="排查需要")
    assert client.post(url,json=body).status_code in (401,403)
    client.headers.update({"Authorization":"Bearer tok"})
    first = client.post(url,json=body).json()
    assert client.get(url+"/pending").json()["pending"]["id"] == first["id"]
    assert client.post(url+"/"+first["id"]+"/reject",json={}).json()["status"] == "rejected"
    second = client.post(url,json=body).json()
    entry = url+"/"+second["id"]
    assert client.post(entry+"/confirm",json={}).json()["delivery"] == "queued"
    assert client.post(entry+"/confirm",json={}).status_code == 400
    with monkeypatch.context() as m:
        def busy(*args, **kwargs):
            raise hub.HubError("并发已满")
        m.setattr(hub, "continue_task",busy)
        changes.deliver(s,tid,tid)
    assert client.get(url).json()["changes"][0]["delivery"] == "failed"
    retry = lambda: client.post(entry+"/retry",json={"owner":tid})
    assert retry().status_code == 400
    (work/"finish-decision").touch()
    result = await finish(tid,s)
    if result.get("review_id"):
        await finish(result["review_id"],s)
    item = retry().json()
    assert item["delivery"] == "dispatched" and not item.get("error"), item
    new = item["successor"]
    assert retry().status_code == 400
    done = await finish(new,s)
    if done.get("review_id"):
        await finish(done["review_id"],s)
    def control(op):
        return client.post(base+"/manual",json=dict(owner=new,action=op,confirm=True))
    assert control("take").json()["held"]
    assert control("preview").json()["ticket"]
    assert not control("release").json()["held"]
