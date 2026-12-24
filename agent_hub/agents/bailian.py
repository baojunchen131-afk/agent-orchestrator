"""claude-bailian（Claude Code 兼容 CLI）适配器：主控与执行者命令、只读规划、只读审查、输出解析、
PATH 补全和续跑（Plan2 C2）。代码从 bailian.py、stages.py、workers.py、hub.py 逐字迁入，原位置保留同名入口。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .base import Adapter, Capabilities, Parsed, Prepared, ResumeNotSupported
from .common import REVIEW_ALLOWED, REVIEW_TOOLS, git_add_dirs, parse_verdict
from .workbuddy import result

HUB_TOOLS = ("delegate_task", "get_task", "wait_task", "release_worktree", "decision_exchange", "schedule_tasks")


def _hub_root() -> Path:
    """仓库根目录，MCP server 从这里启动。延迟导入：config 在模块加载时会导入 Codex 适配器。"""
    from ..config import HUB_ROOT
    return HUB_ROOT


def execution_command(settings, prompt, cwd, task_id, lead, resume=None):
    tools = ["Read", "Glob", "Grep", "Edit", "Write"]
    servers = {}
    if lead:
        servers["agent_hub"] = {
            "command": sys.executable, "args": ["-m", "agent_hub.server"],
            "cwd": str(_hub_root()),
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


def planner_command(settings, prompt: str) -> tuple[list[str], str]:
    """规划者的只读命令：不挂 Hub MCP 工具，不能写文件、不能派发。prompt 走 stdin。"""
    tools = ["Read", "Glob", "Grep"]
    argv = [*settings.claude_cmd, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
            "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {}}),
            "--tools", ",".join(tools), "--allowedTools", *tools]
    if settings.claude_model:
        argv += ["--model", settings.claude_model]
    return argv, prompt


def review_command(prompt: str, settings, cwd: Path | None = None) -> tuple[list[str], str]:
    """裁判的只读命令：dontAsk，只放行读取工具、只读 git 命令和项目测试；prompt 走 stdin。"""
    # dontAsk：没有预先放行的工具调用直接拒绝；prompt 走 stdin
    extra = git_add_dirs(cwd, settings)  # 审查员要读 worktree 的 git 元数据才能 git diff / log
    argv = [*settings.claude_cmd, "-p", "--output-format", "json", *(["--add-dir", *extra] if extra else []),
            *(["--model", settings.review_model] if settings.review_model else []),
            "--strict-mcp-config", "--tools", REVIEW_TOOLS,
            "--permission-mode", "dontAsk", "--allowedTools", *REVIEW_ALLOWED]
    return argv, prompt


def parse(stdout: str) -> dict:
    """解析 JSON 结果，附带模型列表和裁判结论。"""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return {"text": stdout, "extra": {}}
    parsed = result(data) or {"text": stdout, "extra": {}}
    if isinstance(data, dict) and data.get("modelUsage"):
        parsed["extra"]["models"] = list(data["modelUsage"])
    parsed["extra"]["verdict"] = parse_verdict(parsed["text"])
    return parsed


def path_env(base: dict[str, str]) -> dict[str, str]:
    """claude-bailian 是 `exec claude` 的脚本；claude 装在 nvm 目录下，网页服务的 PATH 不一定包含它。"""
    import glob
    import shutil
    dirs = [os.path.dirname(p) for p in [shutil.which("claude", path=base.get("PATH"))] if p]
    dirs += sorted(os.path.dirname(p) for p in glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/claude")))
    if not dirs:
        # npm 原生包在更新时可能已安装二进制，但 bin/claude 链接尚未生成。
        import platform
        arch = {"arm64": "arm64", "x86_64": "x64"}.get(platform.machine())
        if arch and platform.system() == "Darwin":
            native = ("~/.nvm/versions/node/*/lib/node_modules/@anthropic-ai/claude-code/"
                      f"node_modules/@anthropic-ai/claude-code-darwin-{arch}/claude")
            dirs.extend(os.path.dirname(p) for p in sorted(glob.glob(os.path.expanduser(native)), reverse=True)
                        if os.path.isfile(p) and os.access(p, os.X_OK))
    path = os.pathsep.join(dict.fromkeys([*dirs, *base.get("PATH", "").split(os.pathsep)]))
    return {**base, "PATH": path}


def _resume(argv, session_id, prompt):
    return Prepared(argv=list(argv) if "--resume" in argv else [*argv, "--resume", session_id], stdin=prompt)


class BailianAdapter(Adapter):
    name, label, command_field = "claude", "claude-bailian", "claude_cmd"
    capabilities = Capabilities(lead=True, worker=True, planner=True, reviewer=True, resume_roles=("lead", "worker"),
                                model_per_task=True, session_ids=True, reports_usage=True)
    model_field = "claude_model"
    prepare_roles = ("lead", "worker", "planner", "reviewer")

    def failure(self, parsed, result, meta, task_dir):
        if result["status"] == "succeeded":
            if parsed["extra"].get("is_error") is not False or not parsed["text"].strip():
                result.update(status="failed", error="百炼执行失败或未返回有效的 CLI 结果")

    def prepare(self, prompt, settings, *, role="worker", cwd=None, task_id="", session_id=None, **options) -> Prepared:
        """lead / worker 需要 task_id（主控挂载的 MCP 以它作为父任务），session_id 用于续跑原会话。"""
        self.check_role(role)
        if role == "reviewer":
            argv, stdin = review_command(prompt, settings, cwd)
        elif role == "planner":
            argv, stdin = planner_command(settings, prompt)
        else:
            argv, stdin = execution_command(settings, prompt, cwd, task_id, role == "lead", session_id)
        return Prepared(argv=argv, stdin=stdin)

    def parse_result(self, stdout) -> Parsed:
        parsed = parse(stdout)
        return Parsed(text=parsed["text"], extra=parsed["extra"])

    def environment(self, base, task_dir, settings):
        return path_env(base)

    def resume(self, argv, session_id, prompt) -> Prepared:
        if not session_id:
            raise ResumeNotSupported("claude-bailian 没有可续跑的会话标识")
        return _resume(argv, session_id, prompt)
