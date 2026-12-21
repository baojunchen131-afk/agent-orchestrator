"""Codex CLI non-interactive Worker."""
import json
import os
import shutil
from pathlib import Path

APP = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"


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
    from .config import SECRET_KEYS, worker_env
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
              + ',args=["-m","agent_hub.server"],cwd=' + quote(Path(__file__).resolve().parents[1])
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
