"""Claude Code via claude-bailian: explicit execution roles, separate from review."""
import json
import sys
from pathlib import Path

HUB_TOOLS = ("delegate_task", "get_task", "wait_task", "release_worktree", "decision_exchange", "schedule_tasks")


def command(settings, prompt, cwd, task_id, lead, resume=None):
    tools = ["Read", "Glob", "Grep", "Edit", "Write"]
    servers = {}
    if lead:
        servers["agent_hub"] = {
            "command": sys.executable, "args": ["-m", "agent_hub.server"],
            "cwd": str(Path(__file__).resolve().parents[1]),
            "env": {"AGENT_HUB_PARENT_TASK": task_id, "AGENT_HUB_HOME": str(settings.home)},
        }
        tools.extend("mcp__agent_hub__" + name for name in HUB_TOOLS)
        role = ("你是 Agent Hub 主控。任务复杂时使用 agent_hub 的 delegate_task 拆解派发，"
                "worker 可用 auto，cwd 传目标目录，隔离并行使用 isolate=true。用 wait_task 等待结果。"
                "优先让子任务只读分析，检查实际结果后在主目录整合，释放干净的子工作树。"
                "不得隐藏未完成的工作，报告格式为 ## 结论、## 验收、## 需要用户决定的事项（无则写无）。")
    else:
        role = "你是执行 Worker，仅完成指定工作并汇报变更和验证结果。"
    argv = [*settings.claude_cmd, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
            "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": servers}),
            "--tools", ",".join(tools), "--allowedTools", *tools]
    if settings.claude_model:
        argv += ["--model", settings.claude_model]
    if resume:
        argv += ["--resume", resume]
    return argv, f"{role}\n仅在 {cwd} 内操作。没有 shell 权限，不提交、不推送。\n{prompt}"
