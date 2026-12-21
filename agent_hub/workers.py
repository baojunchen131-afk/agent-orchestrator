"""每个 worker 的命令行拼装和输出解析。新增 worker 只需要改这个文件。"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Literal

from .config import Settings

Worker = Literal["kiro", "dsh", "codex", "workbuddy", "claude"]
# claude 的主控和执行权限由 bailian.command 单独构建，审查使用只读命令。
WORKERS: tuple[str, ...] = ("kiro", "dsh", "codex", "workbuddy", "claude")
# MCP 派发的 Kiro 仅作执行者，不挂载主控工具。
SUB_WORKERS = WORKERS
KIRO_AGENT = "orchestrator"
# 审查员只读：只开放读取工具和不会改文件的 git 命令，以及常见的测试命令（运行项目自己的测试）
REVIEW_TOOLS = "Read,Grep,Glob,Bash"
REVIEW_ALLOWED = [
    "Read", "Grep", "Glob",
    "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git status:*)", "Bash(ls:*)",
    "Bash(pytest:*)", "Bash(python3 -m pytest:*)", "Bash(python3 -m unittest:*)", "Bash(uv run pytest:*)",
    "Bash(npm test:*)", "Bash(go test:*)", "Bash(cargo test:*)",
    # 项目自带的虚拟环境和 node 测试（审查员常用，之前被拒导致“只能静态推演”）
    "Bash(.venv/bin/python -m pytest:*)", "Bash(.venv/bin/pytest:*)", "Bash(.venv/bin/python -m unittest:*)",
    "Bash(uv run python -m pytest:*)", "Bash(node --test:*)", "Bash(npx vitest run:*)", "Bash(npx jest:*)",
]
VERDICT_RE = re.compile(r"```json\s*(.*?)\s*```", re.S)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")

REPORT_FOOTER = """

---
完成后请按以下格式汇报（这段汇报会被主控 agent 读取）：
1. 结论：完成 / 部分完成 / 失败
2. 改动的文件列表
3. 执行过的验证命令及结果
4. 遗留问题或需要主控决定的事项
"""


def task_agent_name(task_id: str) -> str:
    return f"{KIRO_AGENT}-{task_id}"


def write_task_agent(settings: Settings, task_id: str, project_dir: Path, agent_task_id: str | None = None, *, worker_dir: Path | None = None) -> Path:
    """基于 .kiro/agents/orchestrator.json 生成本任务专用的 agent，按配置收紧写入范围和只读目录。

    文件写在 <kiro_workspace>/.kiro/agents/ 下（Kiro 只从这里加载工作区 agent），任务结束后由 runner 删除。
    """
    agents = settings.kiro_workspace / ".kiro/agents"
    base = json.loads((agents / f"{KIRO_AGENT}.json").read_text(encoding="utf-8"))
    if worker_dir is not None:
        agents = worker_dir / ".kiro/agents"
        agents.mkdir(parents=True, exist_ok=True)
        local = ["read", "write", "shell", "grep", "glob", "code", "todo_list"]
        base.update(prompt="你是 Kiro 执行者。自己完成任务并测试，禁止派发子任务。用 ## 结论 汇报结果。",
                    description="独立执行任务", tools=local, mcpServers={},
                    allowedTools=[t for t in base.get("allowedTools", []) if t in local])
    else:
        # 主控批量调度需要无人值守续调：把 schedule_tasks 加入 agent-hub 的自动批准白名单
        hub_server = (base.get("mcpServers") or {}).get("agent-hub")
        if isinstance(hub_server, dict):
            approve = hub_server.setdefault("autoApprove", [])
            if isinstance(approve, list) and "schedule_tasks" not in approve:
                approve.append("schedule_tasks")
    tools = base.setdefault("toolsSettings", {})
    write = tools.setdefault("write", {})
    shell = tools.setdefault("shell", {})
    if settings.kiro_write_scope == "target":
        writable = [str(project_dir)]
    else:
        writable = [str(r) for r in settings.allowed_roots]
    write["allowedPaths"] = [f"{p}/**" for p in writable]
    denied = list(write.get("deniedPaths") or [])
    denied_cmds = list(shell.get("deniedCommands") or [])
    from .config import protected_dirs
    home = str(Path.home())
    for ro in [*settings.read_only_roots, *protected_dirs(settings)]:
        if f"{ro}/**" not in denied:
            denied.append(f"{ro}/**")
        # shell 不受 write 的路径限制；凡是提到这些目录的命令一律拒绝，防止 sed -i / cp 之类绕过。
        # 同时覆盖 ~/ 和 $HOME/ 写法。这只是正则，换写法（cd 相对路径等）仍能绕过，真正的隔离要靠系统沙箱。
        forms = {str(ro)}
        if str(ro).startswith(home + "/"):
            rel = str(ro)[len(home) + 1:]
            forms |= {f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}"}
        for form in sorted(forms):
            pat = f".*{re.escape(form)}.*"
            if pat not in denied_cmds:
                denied_cmds.append(pat)
    write["deniedPaths"] = denied
    shell["deniedCommands"] = denied_cmds
    # 继续任务时沿用原任务的 agent 名：Kiro 续接会话时要找到同名 agent，否则会退回默认 agent
    base["name"] = task_agent_name(agent_task_id or task_id)
    notes = [f"本任务可写目录：{', '.join(writable)}。其他目录只能读。"]
    if settings.read_only_roots:
        notes.append("只读参考目录（只能用 read / grep / glob / code 读取，shell 命令中出现这些路径会被拒绝，"
                     "不能作为派发给 worker 的 cwd）：" + ", ".join(str(r) for r in settings.read_only_roots))
    base["prompt"] = base.get("prompt", "") + "\n\n" + "\n".join(notes)
    path = agents / f"{base['name']}.json"
    path.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# Kiro 网络类错误：可以续接原会话重试
KIRO_TRANSIENT_RE = re.compile(
    r"dispatch failure|error sending request|having trouble responding|connection (reset|refused|closed)"
    r"|ServiceUnavailable|InternalServerException|ThrottlingException|too many requests", re.I)
SESSION_TAG = "agent-hub 任务"


def kiro_prompt(task: str, project_dir: str, task_id: str = "") -> str:
    """Kiro 在 workspace 根目录运行（为了加载 .kiro），目标项目目录通过 prompt 告诉它。

    开头带上 task_id：Kiro 会话的标题取自第一条消息，runner 据此找到本任务对应的会话，用于续跑。
    """
    tag = f"【{SESSION_TAG} {task_id}】\n" if task_id else ""
    return (
        f"{tag}目标项目目录：{project_dir}\n"
        "（你运行在 workspace 根目录。派发给 worker 时，cwd 传目标项目目录或其中的子目录；"
        "只修改目标项目目录内的文件。）\n\n"
        f"用户任务：\n{task.strip()}\n"
    )


def kiro_fix_prompt(issues: list[dict], human: list[dict], round_no: int, review_id: str) -> str:
    """审查不通过时交回给 Kiro 的修复要求（续接原会话）。"""
    fmt = lambda n, i: (f"{n}. [{i.get('severity', '')}] {i.get('file', '')}{':' + str(i['line']) if i.get('line') else ''} "
                        f"{i.get('problem', '')}\n   责任子任务：{i.get('unit_id') or '主控核对'}"
                        f"\n   验收项：{i.get('acceptance') or '核对原需求'}\n   证据：{i.get('evidence', '')}")
    text = (f"独立审查（任务 {review_id}）没有通过，这是第 {round_no} 轮自动修复。"
            "审查员看不到你的汇报，可能误报：先逐条复现确认问题是否真实存在，再修复真实的问题；不属实的在汇报里说明理由。"
            "修复后重新运行验收命令。\n\n需要修复的问题：\n" + "\n".join(fmt(n + 1, i) for n, i in enumerate(issues)))
    if human:
        text += ("\n\n下面这些问题审查员认为需要用户决定，不要处理，原样写进汇报的“需要用户决定的事项”：\n"
                 + "\n".join(fmt(n + 1, i) for n, i in enumerate(human)))
    return text


def kiro_continue_prompt(extra: str, project_dir: str, interrupted: bool = False) -> str:
    head = ("上一轮因为网络中断退出了。请从中断的地方继续完成原任务，不要从头重做。"
            if interrupted else "继续这个会话里的任务。")
    return (
        f"{head}\n目标项目目录仍是：{project_dir}\n"
        "之前派发的子任务如果还在运行，用 wait_task 继续等待它们的结果；已经结束的用 get_task 查看。"
        "如果之前用 schedule_tasks 提交过批量调度，继续空参调用 schedule_tasks() 直到 done=true。"
        "完成后按原来的格式汇报（## 结论 开头）。\n"
        + (f"\n补充要求：\n{extra.strip()}\n" if extra.strip() else "")
    )


def kiro_resume_argv(argv: list[str], session_id: str, prompt: str) -> list[str]:
    """在原来的 kiro 命令上插入 --resume-id，并替换最后的 prompt。"""
    i = argv.index("chat") + 1
    return [*argv[:i], "--resume-id", session_id, *argv[i:-1], prompt]


def dsh_model_patch(settings: Settings) -> Path:
    """写出（或复用）一个 dsh patch 文件，把 agent-default-model 设为 settings.dsh_model。"""
    provider, model = settings.dsh_model.split("/", 1)  # 已由 config.validate 校验格式
    path = settings.home / "dsh-patches" / f"{provider}__{model}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = [{"id": "agent-default-model", "name": "@deepseek-ai/dsh-agent-default-model",
              "config": {"provider": provider, "model": model}}]
    path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def git_dirs_outside(cwd: Path | None) -> list[str]:
    """cwd 所在 git 仓库的元数据目录里，不在 cwd 之内的那些（物理绝对路径）。

    git worktree 的元数据在主仓库的 .git/worktrees/<名> 和 .git 下；cwd 是仓库子目录时 .git 也在 cwd 外。
    worker 的沙箱只放行 cwd，不加这些目录就没法 git add / commit（写 index、objects、refs 被拒绝）。
    """
    if cwd is None:
        return []
    try:
        out = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    base = Path(cwd).resolve()
    dirs = []
    for line in out.stdout.splitlines():
        p = Path(line.strip()).resolve()
        if line.strip() and not (p == base or p.is_relative_to(base)) and str(p) not in dirs:
            dirs.append(str(p))
    # git-dir（worktrees/<名>）在 common-dir 之内时只需要 common-dir
    return [d for d in dirs if not any(d != o and Path(d).is_relative_to(o) for o in dirs)]


def _git_add_dirs(cwd: Path | None, settings: Settings) -> list[str]:
    """同 git_dirs_outside，但去掉受保护目录（agent-hub 自身、.kiro）里的 .git，避免借 worktree 绕过保护。"""
    from .config import protected_dirs
    prot = protected_dirs(settings)
    return [d for d in git_dirs_outside(cwd)
            if not any(Path(d) == p or Path(d).is_relative_to(p) for p in prot)]


def build_command(worker: str, prompt: str, settings: Settings, kiro_agent: str | None = None,
                  cwd: Path | None = None) -> tuple[list[str], str | None]:
    """返回 (argv, stdin 文本)。全部用 argv 列表执行，不经过 shell。"""
    if worker == "kiro":
        # 汇报格式写在 orchestrator agent 的 prompt 里，这里不再追加 REPORT_FOOTER。
        # 工具权限由 .kiro/agents/orchestrator.json 控制，不使用 --trust-all-tools。
        agent = kiro_agent or KIRO_AGENT
        argv = [*settings.kiro_cmd, "chat", "--no-interactive", "--agent", agent, "--wrap", "never"]
        if settings.kiro_model:
            argv += ["--model", settings.kiro_model]
        return [*argv, prompt], None
    if worker == "claude":
        # dontAsk：没有预先放行的工具调用直接拒绝；prompt 走 stdin
        extra = _git_add_dirs(cwd, settings)  # 审查员要读 worktree 的 git 元数据才能 git diff / log
        argv = [*settings.claude_cmd, "-p", "--output-format", "json", *(["--add-dir", *extra] if extra else []),
                *(["--model", settings.review_model] if settings.review_model else []),
                "--strict-mcp-config", "--tools", REVIEW_TOOLS,
                "--permission-mode", "dontAsk", "--allowedTools", *REVIEW_ALLOWED]
        return argv, prompt
    full_prompt = prompt.rstrip() + REPORT_FOOTER
    if worker == "codex":
        from .codex import command
        return command(settings, full_prompt)
    if worker == "dsh":
        # dsh headless：执行一个任务，最终回答打印到 stdout 后退出；退出码 0 表示成功。
        # dsh_model 不为空时，用 --patch 叠加一层只改默认模型的配置，不动用户的 cordis.patch.yml
        patch = [] if not settings.dsh_model else ["--patch", str(dsh_model_patch(settings))]
        # --json：输出逐行事件（session / text / status / final），能拿到会话 id，最终回答在 final 事件里
        add_dirs = [a for d in _git_add_dirs(cwd, settings) for a in ("--add-dir", d)]
        return [*settings.dsh_cmd, "--profile", "headless", *patch, "--json", *add_dirs, full_prompt], None
    if worker == "workbuddy":
        # codebuddy -p：非交互模式，prompt 走 stdin，避免超长参数；json 输出便于解析。
        argv = [
            *settings.wb_cmd,
            "-p",
            "--output-format",
            "json",
            "--permission-mode",
            settings.wb_permission_mode,
        ]
        if settings.wb_model:
            argv += ["--model", settings.wb_model]
        extra = _git_add_dirs(cwd, settings)
        if extra:
            argv += ["--add-dir", *extra]
        return argv, full_prompt
    raise ValueError(f"未知 worker: {worker}，可选值: {', '.join(WORKERS)}")


def _wb_result(data) -> dict | None:
    """从 codebuddy 的输出里找最终结果：可能是单个对象，也可能是消息数组（完整版 CLI）。"""
    items = data if isinstance(data, list) else [data]
    for item in reversed(items):
        if isinstance(item, dict) and "result" in item:
            extra = {k: item[k] for k in ("is_error", "session_id", "total_cost_usd", "num_turns") if k in item}
            if isinstance(item.get("usage"), dict):
                usage = item["usage"]
                extra["usage"] = {"input_tokens": usage.get("input_tokens", 0),
                                  "output_tokens": usage.get("output_tokens", 0),
                                  "cached_input_tokens": usage.get("cache_read_input_tokens", 0)}
            return {"text": str(item["result"]), "extra": extra}
    return None


def parse_verdict(text: str) -> dict | None:
    """取审查输出里最后一个 ```json 代码块，规范成 {verdict, summary, issues}。"""
    blocks = VERDICT_RE.findall(text or "")
    if not blocks:
        return None
    try:
        data = json.loads(blocks[-1])
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("issues"), list):
        return None
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in ("pass", "fail"):
        return None
    issues = data["issues"]
    for i in issues:
        if not isinstance(i, dict):
            return None
        severity = str(i.get("severity", "")).strip().lower()
        if severity not in ("high", "medium", "low"):
            return None
        i["severity"] = severity
        nh = i.get("needs_human")
        i["needs_human"] = nh is True or str(nh).lower() in ("true", "1", "yes")
    # 有 high / medium 问题就不能算通过，防止审查员自相矛盾
    if any(i["severity"] in ("high", "medium") for i in issues):
        verdict = "fail"
    return {"verdict": verdict,
            "summary": str(data.get("summary", "")), "issues": issues}


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text).replace("\r", "")


def _dsh_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(e, dict) and "type" in e:
                events.append(e)
    return events


def dsh_event_text(e: dict) -> str:
    """把一条 dsh 事件转成给人看的一行（实时日志用）；不需要显示的返回空串。"""
    t = e.get("type")
    if t == "session":
        return f"[会话 {e.get('sessionId', '')}]\n"
    if t == "text":
        return str(e.get("text", ""))
    if t == "final":
        return ""  # 和前面的 text 事件重复
    if t == "thinking":
        return f"\n[思考] {str(e.get('text', '')).strip()}\n"
    if t == "status":
        phase = e.get("phase", "")
        if phase == "turn_end":
            return f"\n[第 {e.get('turn')} 轮结束：{(e.get('reason') or {}).get('kind', '')}]\n"
        return ""
    body = json.dumps({k: v for k, v in e.items() if k != "type"}, ensure_ascii=False)
    return f"\n[{t}] {body[:300]}\n"


def parse_output(worker: str, stdout: str) -> dict:
    """把 worker 的原始输出整理成 {text, extra}。"""
    if worker == "codex":
        from .codex import parse
        parsed = parse(stdout)
        if not parsed["extra"].get("codex_error"):
            parsed["extra"]["verdict"] = parse_verdict(parsed["text"])
        return parsed
    if worker == "dsh":
        events = _dsh_events(stdout)
        if not events:
            return {"text": stdout, "extra": {}}  # 旧任务是纯文本输出
        sid = next((e.get("sessionId") for e in events if e.get("sessionId")), "")
        final = next((e for e in reversed(events) if e.get("type") == "final"), None)
        text = str(final.get("text", "")) if final else "".join(
            str(e.get("text", "")) for e in events if e.get("type") == "text")
        extra = {"session_id": sid} if sid else {}
        if final and (final.get("reason") or {}).get("kind") not in (None, "completed"):
            extra["finish_reason"] = final["reason"]["kind"]
        steps = [e.get("usage") for e in events if e.get("phase") == "step_end" and isinstance(e.get("usage"), dict)]
        if steps:
            extra["usage"] = {key: sum(step.get(raw, 0) or 0 for step in steps) for key, raw in
                              (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
                               ("cached_input_tokens", "cacheReadTokens"))}
        return {"text": text, "extra": extra}
    if worker == "kiro":
        text = strip_ansi(stdout)
        # Kiro 的输出里先是工具调用过程，最终汇报以 “## 结论” 开头（orchestrator agent 规定的格式）
        idx = text.rfind("## 结论")
        if idx != -1:
            from .issues import restore_kiro_blocks
            report = restore_kiro_blocks(text[idx:])
            return {"text": report.strip(), "extra": {"report_found": True}}
        # Kiro 将最后一条独立回复的起始标记渲染为 “> ”。只接收尾部完整 JSON。
        markers = list(re.finditer(r"(?im)^> (hub_acceptance(?:[ \t]+json)?[ \t]*\n)\s*(?=[{\[])", text))
        if markers:
            last = markers[-1]
            try:
                json.loads(text[last.end():])
            except (ValueError, RecursionError):
                pass
            else:
                text = text[:last.start()] + text[last.start(1):]
        return {"text": text, "extra": {"report_found": False}}
    if worker == "claude":
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            return {"text": stdout, "extra": {}}
        parsed = _wb_result(data) or {"text": stdout, "extra": {}}
        if isinstance(data, dict) and data.get("modelUsage"):
            parsed["extra"]["models"] = list(data["modelUsage"])
        parsed["extra"]["verdict"] = parse_verdict(parsed["text"])
        return parsed
    if worker == "workbuddy":
        try:
            parsed = _wb_result(json.loads(stdout))
            if parsed:
                return parsed
        except json.JSONDecodeError:
            pass
        for line in reversed(stdout.strip().splitlines()):
            try:
                parsed = _wb_result(json.loads(line))
            except json.JSONDecodeError:
                continue
            if parsed:
                return parsed
    return {"text": stdout, "extra": {}}
