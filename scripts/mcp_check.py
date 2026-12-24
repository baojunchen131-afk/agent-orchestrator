"""检查 Kiro 的 agent-hub MCP 配置能否启动：初始化、发现工具、执行只读查询（list_tasks、check_workers）。

--sandbox 时用 Hub 给 Kiro 主控的同类 macOS 沙箱启动（Hub 仓库与 .kiro 只读，只允许写临时目录），
复现主控在沙箱中启动 MCP 的环境。不修改任何配置，不派发任务。
用法：.venv/bin/python scripts/mcp_check.py [--config <mcp.json>] [--sandbox] [--home <临时 Hub 目录>]
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DEFAULT = ROOT.parent / ".kiro" / "settings" / "mcp.json"


async def check(command, args, env, timeout):
    from mcp import Client, StdioServerParameters
    params = StdioServerParameters(command=command, args=args, env=env)
    async with Client(params) as client:
        tools = sorted(t.name for t in (await client.list_tools()).tools)
        tasks = await client.call_tool("list_tasks", {"limit": 3})
        workers = await client.call_tool("check_workers", {})
        assert not tasks.is_error and not workers.is_error, (tasks.content, workers.content)
        return tools, json.loads(workers.content[0].text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT)
    parser.add_argument("--sandbox", action="store_true")
    parser.add_argument("--home", type=Path, help="Hub 数据目录，默认使用临时目录，避免改动真实数据")
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    server = json.loads(args.config.read_text(encoding="utf-8"))["mcpServers"]["agent-hub"]
    command, argv = server["command"], list(server["args"])
    if "--no-sync" not in argv:
        print("警告：启动参数没有 --no-sync，Hub 项目元数据变化后 uv run 会尝试同步环境（KB-028）", flush=True)
    home = args.home or Path(tempfile.mkdtemp(prefix="hub-mcp-"))
    env = {**os.environ, **server.get("env", {}), "AGENT_HUB_HOME": str(home)}
    env.pop("AGENT_HUB_PARENT_TASK", None)
    if args.sandbox:
        from agent_hub import config, sandbox
        if not sandbox.available():
            raise SystemExit("本机没有 sandbox-exec")
        settings = config.load_settings()
        scratch = Path(tempfile.mkdtemp(prefix="hub-mcp-sb-"))
        profile = scratch / "sandbox.sb"
        profile.write_text(sandbox.build_profile([home, scratch], [*config.protected_dirs(settings)]), encoding="utf-8")
        argv = sandbox.wrap([command, *argv], profile)
        command, argv = argv[0], argv[1:]
    tools, workers = asyncio.run(asyncio.wait_for(check(command, argv, env, args.timeout), args.timeout))
    required = {"delegate_task", "wait_task", "get_task", "schedule_tasks", "decision_exchange", "list_tasks"}
    missing = required - set(tools)
    print("tools", len(tools), ", ".join(tools))
    print("check_workers home", workers.get("home"))
    if missing:
        raise SystemExit(f"缺少工具：{sorted(missing)}")
    print("PASS" + ("（沙箱）" if args.sandbox else ""))


if __name__ == "__main__":
    main()
