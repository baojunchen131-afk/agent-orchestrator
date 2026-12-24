"""单个 Runner 的超时恢复策略。保留工作目录、任务归属、权限和原预算。"""
import json
import os
import time
from pathlib import Path

from .. import budgets, codex_recovery, runner_guard
from ..errors import HubError
from ..infrastructure.storage import atomic_write
from ..tasks import repository
from ..workers import kiro_continue_prompt, kiro_resume_argv

LIMIT = 2
HINT = ("上一轮执行超时。先核对已有文件、状态和未完成步骤，保留已经完成的工作。"
        "不得重复派发或重复执行有外部副作用的操作，无法确认时上报人工核对。"
        "不得跳过原验收与审查。")


def remaining_deadline(directory, meta, started):
    """单次重试最多一个原始窗口，且不突破最大执行时间及整链预算。"""
    now = time.time()
    end = min(now + meta["timeout_s"], started + meta.get("max_timeout_s", 3 * meta["timeout_s"]))
    budget = meta.get("budget")
    if meta.get("parent_id"):
        owner = repository.task_path(meta["parent_id"], directory.parent)
        if any((owner / f).exists() for f in ("closing", "cancel_requested", "result.json")):
            raise ValueError("主控已停止或正在退出")
        budget = repository.read_meta(owner).get("budget")
    limit = budgets.effective(budget, meta.get("economy", False)).get("max_duration_s")
    if limit is not None:
        budgets.check_duration(budget, meta.get("economy", False), "超时恢复")
        end = min(end, budget["started_at"] + limit)
    if end <= now:
        raise ValueError("达到最大执行时限")
    return end


def check_stopped(directory):
    runner_guard.ensure_released(directory)
    pending = directory / "live-decisions.json"
    if pending.exists() and repository.read_pending(directory):
        raise ValueError("仍有待答复的人工决策")


def command(directory: Path, meta, lead, session):
    """只在能确认会话时恢复主控。普通 Worker 复用原命令和输入。"""
    argv = list(meta["argv"])
    worker = meta["worker"]
    if lead:
        if not session:
            raise ValueError("无法唯一确认原主控会话")
        if worker == "kiro":
            if "--resume-id" in argv:
                i = argv.index("--resume-id")
                del argv[i:i + 2]
            return kiro_resume_argv(argv, session, kiro_continue_prompt(HINT, meta["cwd"])), b""
        if worker == "codex":
            return codex_recovery.resume_argv(argv, session), HINT.encode()
        if worker == "claude":
            if "--resume" not in argv:
                argv.extend(["--resume", session])
            return argv, HINT.encode()
        raise ValueError("主控不支持会话恢复")
    if worker in ("kiro", "dsh"):
        argv[-1] = HINT + "\n" + argv[-1]
        return argv, b""
    stdin = directory / "stdin.txt"
    if not stdin.exists():  # 提示词在命令行中的其他 Worker：原命令重跑
        return argv, b""
    return argv, (HINT + "\n").encode() + stdin.read_bytes()


def rotate_logs(directory, streams, number):
    # 未完成的 JSON、验收证据和登录错误不能被当成本轮结果。
    for name, stream in zip(("stdout", "stderr"), streams):
        stream.flush()
        path = directory / (name + ".log")
        path.replace(directory / f"{name}.timeout-{number}.log")
        # 保留 runner 持有的文件对象，后续收尾仍用当前轮的日志。
        with path.open("wb") as fresh:
            os.dup2(fresh.fileno(), stream.fileno())


def pause(result, directory, reason):
    executions = 1 + sum(r.get("kind") == "timeout" for r in result.get("resumes", []))
    result.update(needs_human=True, retry_pause={"reason": reason, "attempts": [directory.name],
                                               "executions": executions})
    result["error"] += "。已暂停自动恢复：" + reason


def recover(directory, meta, *, lead, started, streams, resumes, session, launch, cancelled):
    """返回末轮退出码、超时状态、验收截止时间及暂停原因。"""
    deadline = started + meta["timeout_s"]
    code = None
    limit = min(LIMIT, meta.get("timeout_retries", 0))
    if limit <= 0:
        return code, True, deadline, ""
    for number in range(1, limit + 1):
        try:
            check_stopped(directory)
            argv, data = command(directory, meta, lead, session)
            deadline = remaining_deadline(directory, meta, started)
            if cancelled():
                return code, True, deadline, "已取消"
            rotate_logs(directory, streams, number)
            event = dict(kind="timeout", at=time.time(), reason=f"执行超时，第 {number} 次恢复",
                         attempt=number, deadline=deadline)
            # 先登记，避免主控在续接后重发已有子任务。
            resumes.append(event)
            atomic_write(directory / "resumes.json", json.dumps(resumes, ensure_ascii=False))
            code, expired = launch(argv, data, deadline)
            if lead and meta["worker"] == "codex" and not expired and not cancelled():
                stream = codex_recovery.Stream(directory / "stdout.log", expected=session)
                stream.update(final=True)
                if stream.wrong_session or stream.session != session:
                    return code, True, deadline, "Codex 续跑未确认原会话"
            if not expired or cancelled():
                return code, expired, deadline, ""
        except (HubError, repository.RepositoryError, OSError, ValueError, KeyError) as exc:
            return code, True, deadline, str(exc)
    return code, True, deadline, f"已用完 {limit} 次超时恢复，请人工核对进度"
