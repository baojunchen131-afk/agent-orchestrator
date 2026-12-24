"""Codex CLI 适配器：执行者、主控、只读规划、只读审查命令，环境隔离，事件流解析与续跑（Plan2 C2）。

代码从 codex.py、stages.py 和派发步骤逐字迁入，原位置保留同名入口。
"""
import json
import os
import shutil
from pathlib import Path

from .base import Adapter, Capabilities, Parsed, Prepared, ResumeNotSupported
from .common import REPORT_FOOTER, parse_verdict

APP = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"


def _hub_root() -> Path:
    """仓库根目录，MCP server 从这里启动。延迟导入：config 在模块加载时会导入本模块。"""
    from ..config import HUB_ROOT
    return HUB_ROOT


def default_command():
    return [shutil.which("codex") or (APP if Path(APP).is_file() else "codex")]


def command(settings, prompt):
    argv = [*settings.codex_cmd, "exec", "--json", "--sandbox", "workspace-write"]
    if settings.codex_model:
        argv += ["--model", settings.codex_model]
    if settings.codex_effort:
        argv += ["-c", f'model_reasoning_effort="{settings.codex_effort}"']
    return [*argv, "-"], prompt


def environment(task_dir, proxy=""):
    from ..config import SECRET_KEYS, worker_env
    env = worker_env(os.environ.copy())
    if os.environ.get("AGENT_HUB_PARENT_TASK"):
        env["CODEX_SQLITE_HOME"] = str(task_dir)
    for key in (*SECRET_KEYS, "AGENT_HUB_PARENT_TASK", "CODEX_THREAD_ID"):
        env.pop(key, None)
    if proxy:
        for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
            env[key] = proxy
    return env


def parse(stdout):
    text = error = ""
    extra = {"codex_completed": False}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "thread.started":
            extra["session_id"] = event.get("thread_id")
        elif kind == "turn.started":
            extra["codex_completed"] = False
            text = error = ""
        elif kind == "item.completed":
            item = event.get("item") or {}
            if (isinstance(item, dict) and item.get("type") == "agent_message"
                    and item.get("phase") in (None, "final_answer")):
                text = str(item.get("text") or "").strip()
        elif kind == "turn.completed":
            extra["codex_completed"] = True
            extra["usage"] = event.get("usage") or {}
        elif kind in ("turn.failed", "error"):
            extra["codex_completed"] = False
            detail = event.get("error") or event
            error = str(detail.get("message") if isinstance(detail, dict) else detail)
    if not extra["codex_completed"] or not text:
        extra["codex_error"] = error or "Codex 未返回完整的 turn.completed 和最终回复"
    return {"text": text or error, "extra": extra}


def lead_command(settings, prompt, cwd, task_id, economy):
    import sys
    # Per-process MCP configuration. No global Codex config edits.
    quote = lambda v: json.dumps(str(v), ensure_ascii=False)
    tools = ["delegate_task", "wait_task", "get_task", "release_worktree", "decision_exchange", "schedule_tasks"]
    approvals = ",".join(name + '={approval_mode="approve"}' for name in tools)
    server = ('mcp_servers.agent_hub={command=' + quote(sys.executable)
              + ',args=["-m","agent_hub.server"],cwd=' + quote(_hub_root())
              + ',env={AGENT_HUB_PARENT_TASK=' + quote(task_id)
              + ',AGENT_HUB_HOME=' + quote(settings.home) + '},startup_timeout_sec=30,'
              + 'enabled_tools=' + json.dumps(tools) + ',tools={' + approvals + '}}')
    argv, _ = command(settings, "")
    pos = len(settings.codex_cmd) + 2
    argv[pos:pos] = ["-c", server]
    instructions = (
        f"你是 Agent Hub 主控。唯一目标项目为 {cwd}。只在这个目录内操作。"
        "小任务直接完成。独立子任务通过 agent_hub 的 delegate_task 派发，worker=auto 自动路由，"
        "用户点名时按指定 worker。cwd 传当前项目绝对路径。同仓并行时每个任务 isolate=true，"
        "提示词用相对路径。等待所有 wait_task 结束，检查返回的 cwd 的 diff 和新文件。"
        "默认不提交。优先让并行子任务只读分析，在主目录整合建议并测试，释放干净的子工作树。"
        "未经授权不执行 Git 提交，未整合、未验证或失败时明确报告，不能声称交付。禁止推送。不要自行发起审查，Hub 会独立审查。"
        "完成后用 ## 结论、## 验收、## 需要用户决定的事项（没有写无）汇报。"
    )
    if economy:
        instructions += "节省模式，优先本地完成，整条任务链最多两次子任务派发。"
    return argv, instructions + "\n用户任务：\n" + prompt


def planner_command(settings, prompt: str) -> tuple[list[str], str]:
    """规划者的只读命令：read-only 沙箱，不要求 Git 仓库，prompt 走 stdin。"""
    argv, _ = command(settings, "")
    argv[argv.index("--sandbox") + 1] = "read-only"
    argv[-1:] = ["--skip-git-repo-check", "-"]  # 只读规划不要求 Git 仓库
    return argv, prompt


def review_command(settings, prompt: str) -> tuple[list[str], str]:
    """裁判的只读命令：read-only 沙箱，审查提示原样走 stdin（不加汇报尾注）。"""
    argv, _ = command(settings, prompt)
    argv[argv.index("--sandbox") + 1] = "read-only"
    return argv, prompt


def parse_result(stdout: str) -> dict:
    """事件流解析；完成且无错误时附带裁判结论。"""
    parsed = parse(stdout)
    if not parsed["extra"].get("codex_error"):
        parsed["extra"]["verdict"] = parse_verdict(parsed["text"])
    return parsed


def resume_argv(argv, session):
    from ..codex_recovery import resume_argv as recover
    return recover(argv, session)


class CodexAdapter(Adapter):
    name, label, command_field = "codex", "Codex", "codex_cmd"
    capabilities = Capabilities(lead=True, worker=True, planner=True, reviewer=True, resume_roles=("lead", "worker"),
                                model_per_task=True, session_ids=True, reports_usage=True)
    model_field = "codex_model"
    prepare_roles = ("lead", "worker", "planner", "reviewer")

    def failure(self, parsed, result, meta, task_dir):
        extra = parsed["extra"]
        if result["status"] == "timeout":
            if "request timed out" in str(extra.get("codex_error", "")).lower():
                result["error"] += "。Codex 报告请求超时，请检查网络连接"
        if result["status"] in ("succeeded", "failed"):
            if result["status"] == "succeeded" and extra.get("codex_error"):
                result.update(status="failed", error=extra["codex_error"])
            elif result["status"] == "failed" and meta.get("parent_id"):
                errors = (task_dir / "stderr.log").read_text(errors="replace")
                if "initialize in-process app-server" in errors and "Operation not permitted" in errors:
                    result["error"] = "Codex 在主控沙箱内初始化失败，请使用 Hub 直接派发，避免重复重试"

    def prepare(self, prompt, settings, *, role="worker", cwd=None, task_id="", economy=False, **options) -> Prepared:
        """执行者的提示附汇报尾注（与 workers.build_command 一致）；主控需要 task_id。"""
        self.check_role(role)
        if role == "lead":
            argv, stdin = lead_command(settings, prompt, cwd, task_id, economy)
        elif role == "planner":
            argv, stdin = planner_command(settings, prompt)
        elif role == "reviewer":
            argv, stdin = review_command(settings, prompt)
        else:
            argv, stdin = command(settings, prompt.rstrip() + REPORT_FOOTER)
        return Prepared(argv=argv, stdin=stdin)

    def parse_result(self, stdout) -> Parsed:
        parsed = parse_result(stdout)
        return Parsed(text=parsed["text"], extra=parsed["extra"])

    def environment(self, base, task_dir, settings):
        """Codex 从当前进程环境重新构建（剔除密钥、隔离状态库、设置代理），不使用 base。"""
        return environment(task_dir, settings.codex_proxy)

    def resume(self, argv, session_id, prompt) -> Prepared:
        if not session_id:
            raise ResumeNotSupported("Codex 没有可续跑的会话标识")
        return Prepared(argv=resume_argv(argv, session_id), stdin=prompt)
