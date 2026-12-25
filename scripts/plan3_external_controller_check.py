"""Plan3 C 阶段外部主控验收：以 MCP 客户端身份连接临时 Hub 的 agent-hub 服务（假 dsh，不调用模型）。

外部 Kiro 主控：登记主任务 → 派发两个 Worker → 查询聚合主任务 → 断开后另起连接用凭据恢复绑定 → 再派发一个
→ 完成。另一个连接不出示凭据时不能接管。任务中心只出现一个聚合主任务。
用法：.venv/bin/python scripts/plan3_external_controller_check.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def session(env, fn):
    from mcp import Client, StdioServerParameters
    params = StdioServerParameters(command=sys.executable, args=["-m", "agent_hub.server"], env=env)
    async with Client(params) as client:
        async def call(name, **args):
            r = await client.call_tool(name, args)
            return json.loads(r.content[0].text)
        return await fn(call)


def main():
    base = Path(tempfile.mkdtemp(prefix="plan3-ext-")).resolve()
    work, home = base / "work", base / "home"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    env = {**{k: v for k, v in os.environ.items() if k != "AGENT_HUB_PARENT_TASK" and not k.lower().endswith("_proxy")},
           "AGENT_HUB_HOME": str(home), "AGENT_HUB_ALLOWED_ROOTS": str(work), "AGENT_HUB_ENV_FILE": str(base / "none"),
           "AGENT_HUB_DSH_CMD": f"{sys.executable} {ROOT / 'tests' / 'fake_worker.py'}", "PYTHONPATH": str(ROOT)}
    results = []

    def check(name, ok, detail=""):
        results.append(("PASS" if ok else "FAIL", name, detail))

    async def first(call):
        reg = await call("register_main_task", controller="kiro", session_id="kiro-chat-001", prompt="派发页面重构", cwd=str(work))
        check("外部 Kiro 主控登记主任务", reg.get("created") and reg.get("token"), str(reg)[:120])
        again = await call("register_main_task", controller="kiro", session_id="kiro-chat-001", prompt="派发页面重构", cwd=str(work),
                           token=reg["token"])
        check("同一会话重复登记幂等", again.get("main_id") == reg["main_id"] and again.get("created") is False)
        ids = []
        for prompt in ("模板编辑器开发", "第一轮审查意见修复"):
            t = await call("delegate_task", worker="dsh", prompt=prompt, cwd=str(work))
            ids.append(t.get("task_id"))
            await call("wait_task", task_id=t["task_id"], wait_s=20)
        await call("update_main_task", stage="testing", note="两个子任务完成，开始测试")
        row = await call("get_main_task")
        check("子任务归入外部主任务", sorted(u["task_id"] for u in row.get("units", [])) == sorted(ids), str(row)[:200])
        return reg, ids

    reg, ids = asyncio.run(session(env, first))

    async def intruder(call):
        r = await call("register_main_task", controller="kiro", session_id="kiro-chat-001", prompt="接管", cwd=str(work))
        check("其他连接不出示凭据不能接管", "凭据" in r.get("error", ""), str(r)[:120])
        r = await call("complete_main_task", summary="x", main_id=reg["main_id"])
        check("其他连接不能代为完成", "凭据" in r.get("error", ""), str(r)[:120])
    asyncio.run(session(env, intruder))

    async def resume(call):
        r = await call("register_main_task", controller="kiro", session_id="kiro-chat-001", prompt="派发页面重构", cwd=str(work),
                       token=reg["token"])
        check("断开后用凭据恢复绑定", r.get("main_id") == reg["main_id"])
        t = await call("delegate_task", worker="dsh", prompt="自动测试", cwd=str(work))
        await call("wait_task", task_id=t["task_id"], wait_s=20)
        ids.append(t["task_id"])
        row = await call("get_main_task")
        check("恢复后派发的子任务仍归入同一主任务", len(row.get("units", [])) == 3, str(row.get("units"))[:200])
        done = await call("complete_main_task", summary="外部主控声明完成")
        check("外部主控声明完成", done.get("status") == "succeeded")
    asyncio.run(session(env, resume))

    os.environ.update(AGENT_HUB_HOME=str(home), AGENT_HUB_ALLOWED_ROOTS=str(work), AGENT_HUB_ENV_FILE=str(base / "none"))
    from agent_hub import config, main_tasks
    rows = main_tasks.rebuild(config.load_settings())["tasks"]
    check("任务中心只显示一个聚合主任务", [r["main_id"] for r in rows] == [reg["main_id"]], str([r["main_id"] for r in rows]))
    for status, name, detail in results:
        print(status, name, ("· " + detail) if status == "FAIL" else "")
    bad = sum(s == "FAIL" for s, _, _ in results)
    print(f"PASS {len(results) - bad} · FAIL {bad}")
    print("RESULT", "FAIL" if bad else "PASS")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
