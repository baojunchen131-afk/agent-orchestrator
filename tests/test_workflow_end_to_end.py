"""C1 离线集成验收：真实 MCP 子进程 schedule_tasks + 假 dsh CLI，不调用任何模型。"""
import json
import os
import sys
import time
from pathlib import Path

from mcp import Client, StdioServerParameters

from agent_hub import hub, scheduler
from agent_hub.config import load_settings

ROOT = Path(__file__).resolve().parents[1]
FAKE = """import sys, time
from pathlib import Path
prompt = sys.argv[-1]
if "SLOW" in prompt:
    gate = Path({gate!r})
    for _ in range(400):
        if gate.exists():
            break
        time.sleep(0.05)
print("done: " + prompt.splitlines()[0])
"""


def _node(node_id, priority, depends_on=()):
    prompt = ("SLOW " if node_id == "a" else "") + node_id
    return {"id": node_id, "prompt": prompt, "worker": "dsh", "depends_on": list(depends_on),
            "priority": priority, "isolate": False}


async def test_schedule_tasks_priority_dependency_no_preempt(tmp_path, monkeypatch):
    work, home, gate = tmp_path / "work", tmp_path / "home", tmp_path / "gate"
    work.mkdir()
    fake = tmp_path / "fake_dsh.py"
    fake.write_text(FAKE.format(gate=str(gate)))
    env = {"AGENT_HUB_HOME": str(home), "AGENT_HUB_ENV_FILE": "/nonexistent",
           "AGENT_HUB_ALLOWED_ROOTS": str(work.resolve()), "AGENT_HUB_DSH_CMD": f"{sys.executable} {fake}",
           "AGENT_HUB_MAX_RUNNING": "1", "AGENT_HUB_REVIEW_MODE": "off"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = load_settings()
    assert settings.max_running == 1

    # 有效运行中的主控：meta + 存活的 runner.pid（本测试进程）
    lead = hub.tasks_dir(settings) / "20261221-131900-kiro-c1c1c1"
    lead.mkdir(parents=True)
    (lead / "meta.json").write_text(json.dumps(dict(
        id=lead.name, worker="kiro", created_at=time.time(), cwd=str(work.resolve()),
        prompt="lead", timeout_s=600, argv=[sys.executable, "-c", "pass"])))
    (lead / "runner.pid").write_text(str(os.getpid()))
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    assert hub.get(lead.name, settings)["status"] == "running"

    tasks = [_node("a", 5), _node("b", 1), _node("c", 0), _node("d", 9, ["b"])]
    params = StdioServerParameters(command=sys.executable, args=["-m", "agent_hub.server"], cwd=str(ROOT),
                                   env={**os.environ, hub.PARENT_ENV: lead.name})

    def nodes():
        return {n["id"]: n for n in scheduler.view(lead)["nodes"]}

    async with Client(params) as client:
        async def call(args):
            r = await client.call_tool("schedule_tasks", args)
            data = json.loads(r.content[0].text)
            assert "error" not in data, data
            return data

        await call({"tasks": tasks, "wait_s": 1})
        for _ in range(100):  # 慢任务 a 先实跑，其余等候
            if nodes()["a"].get("task_id"):
                break
            time.sleep(0.05)
        view = nodes()
        assert view["a"].get("task_id") and not any(view[k].get("task_id") for k in "bcd")

        scheduler.prioritize(settings, lead.name, "c", 10)  # 后到低优先项提升，不抢占 a
        await call({"wait_s": 1})
        assert not any(nodes()[k].get("task_id") for k in "bcd")
        gate.write_text("go")

        for _ in range(20):
            view = nodes()
            done = all(n.get("task_id") and (hub.tasks_dir(settings) / n["task_id"] / "result.json").exists()
                       for n in view.values())
            if done:
                break
            await call({})
        assert done, view

    tdir = hub.tasks_dir(settings)
    meta = {k: json.loads((tdir / n["task_id"] / "meta.json").read_text()) for k, n in view.items()}
    result = {k: json.loads((tdir / n["task_id"] / "result.json").read_text()) for k, n in view.items()}
    assert {r["status"] for r in result.values()} == {"succeeded"}, result
    order = sorted(meta, key=lambda k: meta[k]["created_at"])
    assert order == ["a", "c", "b", "d"]
    for earlier, later in zip(order, order[1:]):  # max_running=1：前一个结束后才启动下一个
        assert result[earlier]["finished_at"] <= meta[later]["created_at"]
    assert result["b"]["finished_at"] <= meta["d"]["created_at"]
    # 无重复派发：主控名下恰好 4 个子任务
    children = [d.name for d in tdir.iterdir() if d != lead and (d / "meta.json").exists()
                and json.loads((d / "meta.json").read_text()).get("parent_id") == lead.name]
    assert sorted(children) == sorted(n["task_id"] for n in view.values())
