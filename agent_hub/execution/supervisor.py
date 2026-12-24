"""Runner 的进程监管：进程组启动与停止、取消信号、按墙上时间等待、Codex 断线续接、Kiro 网络中断续跑、
超时恢复，以及巡检挂钩。由 runner.run 调用，收尾（结果解析、子任务、集成、终审、投递）仍在 runner。

取消标记和当前进程由 Supervisor 持有：SIGTERM 处理器、续接循环和集成阶段的构建/测试进程共用同一份状态。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from .. import timeout_recovery
from ..infrastructure.locking import exclusive_lock
from ..infrastructure.storage import atomic_write
from ..tasks.repository import write_result

KILL_GRACE_S = 10
MAX_RESUMES = 2          # 主控网络中断后自动续跑的次数
MIN_RESUME_LEFT_S = 60   # 离超时不到这么多秒就不再续跑


def write_json(path: Path, data: dict) -> None:
    """使用公共 atomic_write（普通模式）。"""
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def stop_group(proc: subprocess.Popen) -> None:
    """先 SIGTERM 整个进程组，宽限期后 SIGKILL，确保 worker 的子进程一起退出。"""
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        except PermissionError:
            pass  # macOS：组内只剩未回收的僵尸进程时返回 EPERM，等组长回收后再判断（KB-022）
        if _group_exited(proc, time.monotonic() + wait):
            return


def _group_exited(proc: subprocess.Popen, deadline: float) -> bool:
    """组长退出后继续探测整个进程组，组员全部退出才算停止（KB-021）。"""
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        return False
    while True:
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def revert_handover(task_dir: Path, meta: dict) -> None:
    """续跑主控没能真正运行时撤销移交：子任务归还原主控，原轮次仍可续跑接管。"""
    source = meta.get("adopts")
    if not source:
        return
    handover = task_dir.parent / source / "handover"
    with exclusive_lock(task_dir.parent / ".lock"):
        try:
            if handover.read_text(encoding="utf-8").strip() == task_dir.name:
                handover.unlink()
        except OSError:
            pass


class Supervisor:
    """一次 Runner 执行的进程状态。"""

    def __init__(self, task_dir: Path):
        from ..runner_guard import RunnerGroups
        self.groups = RunnerGroups(task_dir)
        self.cancelled = False
        self.proc: subprocess.Popen | None = None

    def on_cancel(self, signum, frame):  # noqa: ARG002
        self.cancelled = True
        if self.proc is not None:
            try:
                stop_group(self.proc)
            except OSError:
                pass  # 处理器内抛出的异常会打断主流程、丢失结果（KB-022）；主流程按 cancelled 标记继续收尾

    def start(self, argv, **kwargs) -> subprocess.Popen:
        # 让 on_cancel 指向当前的构建/测试进程，而不是早已退出的 CLI
        self.proc = self.groups.start(argv, **kwargs)
        if self.cancelled:  # 信号落在启动和赋值之间
            stop_group(self.proc)
        return self.proc


def supervise(sup: Supervisor, task_dir: Path, meta: dict, lead: bool):
    """安装取消处理器、发布 runner.pid、启动并监管 worker 直到结束、超时或取消。

    启动前取消或无法启动时写出结果并返回退出码；否则返回本次执行的监管结果，由调用方收尾。
    """
    stdin_file = task_dir / "stdin.txt"
    started = time.time()

    # 先装好处理器再写 pid：hub 只有读到 pid 才会发取消信号，这样信号不会落在空窗期
    signal.signal(signal.SIGTERM, sup.on_cancel)
    pid = task_dir / "runner.pid"
    atomic_write(pid, str(os.getpid()))
    if sup.cancelled or (task_dir / "cancel_requested").exists():
        revert_handover(task_dir, meta)
        if meta.get("agent_file"):
            Path(meta["agent_file"]).unlink(missing_ok=True)
        write_result(task_dir, {"status": "cancelled", "exit_code": None,
                   "duration_s": 0, "finished_at": time.time()})
        return 0

    with (
        open(task_dir / "stdout.log", "wb") as out,
        open(task_dir / "stderr.log", "wb") as err,
        open(stdin_file if stdin_file.exists() else os.devnull, "rb") as inp,
    ):
        try:
            launched_at = time.time()  # worker 进程启动：此前为 Runner 准备阶段
            sup.proc = sup.groups.start(
                meta["argv"], cwd=meta.get("run_dir") or meta["cwd"], stdin=inp, stdout=out, stderr=err
            )
        except OSError as exc:
            revert_handover(task_dir, meta)
            if meta.get("agent_file"):
                Path(meta["agent_file"]).unlink(missing_ok=True)
            write_result(task_dir, {
                "status": "failed", "exit_code": None, "error": f"无法启动 worker: {exc}",
                "launch_permission_denied": isinstance(exc, PermissionError) and exc.filename == meta["argv"][0],
                "duration_s": 0, "finished_at": time.time(),
            })
            return 1

        if sup.cancelled:  # 取消信号在 worker 启动前到达
            stop_group(sup.proc)
        deadline = started + meta["timeout_s"]
        # 自动巡检在本进程里随等待循环执行，不另起常驻进程；取消后不再检查
        patrol_tick = _patrol_ticker(task_dir, meta if lead else {}, lambda: sup.cancelled)
        resumes: list[dict] = []
        recovery_error = sid = None
        if lead and meta.get("worker") == "codex":
            exit_code, timed_out, recovery_error, sid, stream = _codex_reconnect(
                sup, task_dir, meta, deadline, patrol_tick, resumes, out, err)
        else:
            exit_code, timed_out = _wait(sup.proc, deadline, patrol_tick)
            stream = None
        session_id = meta.get("kiro_session_id")
        exit_code, timed_out, session_id = _kiro_resume(sup, task_dir, meta, lead, deadline, patrol_tick, resumes,
                                                        out, err, exit_code, timed_out, session_id)
        exit_code, timed_out, deadline, pause_reason, session_id = _timeout_retry(
            sup, task_dir, meta, lead, started, deadline, patrol_tick, resumes, out, err, exit_code, timed_out,
            session_id, stream)
    return SimpleNamespace(started=started, launched_at=launched_at, exited_at=time.time(), deadline=deadline,
                           exit_code=exit_code, timed_out=timed_out,
                           resumes=resumes, recovery_error=recovery_error, pause_reason=pause_reason,
                           session_id=session_id, patrol_tick=patrol_tick, sid=sid)


def _codex_reconnect(sup, task_dir, meta, deadline, patrol_tick, resumes, out, err):
    """Codex 主控断线后在原会话续接，最多 MAX_RESUMES 次；确认不了原会话就停止恢复。"""
    recovery_error = None
    from agent_hub import codex_recovery
    sid = meta.get("session_id")
    while True:
        offset = resumes[-1]["offset"] if resumes else 0
        stream = codex_recovery.Stream(task_dir / "stdout.log", offset, sid)
        delay = float(os.environ.get("AGENT_HUB_RESUME_DELAY_S", "10")) * (len(resumes) + 1)

        def interrupted(remaining):
            return (len(resumes) < MAX_RESUMES and not sup.cancelled
                    and remaining > MIN_RESUME_LEFT_S + KILL_GRACE_S + delay
                    and not (task_dir / "cancel_requested").exists() and stream.stalled(remaining))

        exit_code, timed_out = _wait(sup.proc, deadline, patrol_tick, interrupted)
        stream.update(final=True)
        if resumes and (stream.wrong_session or stream.session != sid):
            recovery_error = "Codex 续接未确认原会话，已停止自动恢复"
            break
        if (sup.cancelled or timed_out or not stream.reason or len(resumes) >= MAX_RESUMES
                or deadline - time.time() <= MIN_RESUME_LEFT_S + delay):
            break
        sid = stream.session
        wake = time.time() + delay
        while not sup.cancelled and time.time() < wake and not (task_dir / "cancel_requested").exists():
            time.sleep(max(0, min(0.2, wake - time.time())))
        if sup.cancelled or (task_dir / "cancel_requested").exists():
            sup.cancelled = True
            break
        if deadline - time.time() <= MIN_RESUME_LEFT_S:
            break
        try:
            with tempfile.TemporaryFile() as followup:
                followup.write(codex_recovery.prompt(task_dir, meta).encode())
                followup.seek(0)
                if sup.cancelled or (task_dir / "cancel_requested").exists():
                    sup.cancelled = True
                    break
                if deadline - time.time() <= MIN_RESUME_LEFT_S:
                    break
                out.write(b"\n")
                out.flush()
                offset = out.tell()
                sup.proc = sup.groups.start(codex_recovery.resume_argv(meta["argv"], sid),
                                    cwd=meta.get("run_dir") or meta["cwd"], stdin=followup,
                                    stdout=out, stderr=err)
        except (OSError, ValueError) as exc:
            recovery_error = f"Codex 续接失败：{exc}"
            err.write(f"\n{recovery_error}\n".encode())
            exit_code = 1
            break
        resumes.append(dict(at=time.time(), reason=stream.reason, exit_code=exit_code, offset=offset))
        write_json(task_dir / "resumes.json", resumes)
        if sup.cancelled:
            stop_group(sup.proc)
    return exit_code, timed_out, recovery_error, sid, stream


def _kiro_resume(sup, task_dir, meta, lead, deadline, patrol_tick, resumes, out, err, exit_code, timed_out,
                 session_id):
    """Kiro 主控因网络错误退出时续接原会话继续跑，子任务不取消。"""
    # Kiro 因网络错误退出时，续接原会话继续跑（子任务不取消，续跑后的 Kiro 接着等它们）
    while (lead and meta.get("worker") == "kiro" and not sup.cancelled and not timed_out and exit_code != 0
           and len(resumes) < MAX_RESUMES and deadline - time.time() > MIN_RESUME_LEFT_S):
        reason = _transient_error(task_dir, err.tell())
        if not reason:
            break
        session_id = session_id or _find_kiro_session(meta)
        if not session_id:
            break
        resumes.append({"at": time.time(), "reason": reason, "exit_code": exit_code})
        note = f"\n\n===== agent-hub：Kiro 网络中断（{reason}），第 {len(resumes)} 次续接会话 {session_id} =====\n\n"
        out.write(note.encode()); out.flush(); err.write(note.encode()); err.flush()
        time.sleep(float(os.environ.get("AGENT_HUB_RESUME_DELAY_S", "10")) * len(resumes))
        from agent_hub.workers import kiro_continue_prompt, kiro_resume_argv
        argv = kiro_resume_argv(_strip_resume(meta["argv"]), session_id,
                                kiro_continue_prompt("", meta["cwd"], interrupted=True))
        try:
            sup.proc = sup.groups.start(argv, cwd=meta.get("run_dir") or meta["cwd"], stdin=subprocess.DEVNULL,
                                stdout=out, stderr=err)
        except OSError:
            break
        if sup.cancelled:
            stop_group(sup.proc)
        exit_code, timed_out = _wait(sup.proc, deadline, patrol_tick)

    return exit_code, timed_out, session_id


def _timeout_retry(sup, task_dir, meta, lead, started, deadline, patrol_tick, resumes, out, err, exit_code,
                   timed_out, session_id, stream):
    """超时后按 timeout_retries 有限恢复：主控续接原会话，执行者重跑原命令。"""
    pause_reason = ""
    if timed_out and not sup.cancelled and meta.get("timeout_retries") and not meta.get("review_of") and not meta.get("stage"):
        def stopping():
            return sup.cancelled or (task_dir / "cancel_requested").exists()

        def retry(argv, data, until):
            with tempfile.TemporaryFile() as followup:
                followup.write(data)
                followup.seek(0)
                if stopping() or time.time() >= until:
                    return None, True
                sup.proc = sup.groups.start(argv, cwd=meta.get("run_dir") or meta["cwd"],
                                    stdin=followup, stdout=out, stderr=err)
            if stopping():
                stop_group(sup.proc)
            return _wait(sup.proc, until, patrol_tick)

        if lead and meta["worker"] == "kiro":
            session_id = session_id or _find_kiro_session(meta, strict=True)
        elif lead and meta["worker"] == "codex":
            session_id = stream.session if not stream.invalid else None
        elif lead:
            session_id = meta.get("session_id")
        exit_code, timed_out, deadline, pause_reason = timeout_recovery.recover(
            task_dir, meta, lead=lead, started=started, streams=(out, err), resumes=resumes,
            session=session_id, launch=retry, cancelled=stopping)
        sup.cancelled = stopping()
    return exit_code, timed_out, deadline, pause_reason, session_id


def _wait(proc: subprocess.Popen, deadline: float, tick=None, interrupted=None) -> tuple[int | None, bool]:
    """用墙上时间判断截止：proc.wait(timeout) 基于 monotonic 时钟，macOS 睡眠期间不计时。

    tick：每次醒来时调用的巡检（自己判断是否到期），步长不超过巡检间隔。
    """
    step = min(5.0, tick.step) if tick else 5.0
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            stop_group(proc)
            return proc.returncode, True
        if interrupted and proc.poll() is None and interrupted(remaining):
            stop_group(proc)
            return proc.returncode, False
        if tick:
            tick(proc)
        try:
            return proc.wait(timeout=min(remaining, step)), False
        except subprocess.TimeoutExpired:
            continue


class _PatrolTicker:
    """把巡检挂在主控 Runner 的等待循环上；巡检出错只记在 patrol_error.log，不影响任务。"""

    def __init__(self, task_dir: Path, cfg: dict, is_cancelled):
        self.task_dir, self.cfg, self.is_cancelled = task_dir, cfg, is_cancelled
        self.step = max(0.2, min(float(cfg["interval_s"]), 5.0))

    def _guard(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            try:
                with (self.task_dir / "patrol_error.log").open("a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
            except OSError:
                pass
            return None

    def __call__(self, proc: subprocess.Popen) -> None:
        # 主控进程已退出时由 Runner 收尾，不再巡检
        if self.is_cancelled() or proc.poll() is not None or (self.task_dir / "cancel_requested").exists():
            return
        from agent_hub import patrol
        self._guard(patrol.tick, self.task_dir.parent, self.task_dir.name, self.cfg)

    def stop(self, reason: str) -> None:
        from agent_hub import patrol
        self._guard(patrol.stop, self.task_dir.parent, self.task_dir.name, reason)


def _patrol_ticker(task_dir: Path, meta: dict, is_cancelled) -> _PatrolTicker | None:
    cfg = meta.get("patrol")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("interval_s"), int) or cfg["interval_s"] <= 0:
        return None  # 非主控、旧记录或已关闭巡检
    return _PatrolTicker(task_dir, cfg, is_cancelled)


def _transient_error(task_dir: Path, _size: int) -> str:
    """stderr 最后一段里是否有网络类错误；返回匹配到的原文片段。"""
    from agent_hub.workers import KIRO_TRANSIENT_RE, strip_ansi
    try:
        with open(task_dir / "stderr.log", "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 8000))
            tail = strip_ansi(fh.read().decode("utf-8", errors="replace"))
    except OSError:
        return ""
    tail = tail.rsplit("===== agent-hub：", 1)[-1]  # 只看最近一次运行
    m = KIRO_TRANSIENT_RE.search(tail)
    return m.group(0) if m else ""


def _startup_offline(task_dir: Path) -> bool:
    try:
        err = (task_dir / "stderr.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "Failed to retrieve MCP settings" in err and "Available models: auto" in err


def _strip_resume(argv: list[str]) -> list[str]:
    if "--resume-id" in argv:
        i = argv.index("--resume-id")
        argv = argv[:i] + argv[i + 2:]
    return argv


def _find_kiro_session(meta: dict, *, strict: bool = False) -> str | None:
    """按会话标题里的 “agent-hub 任务 <task_id>” 找到本任务的 Kiro 会话（会话按运行目录存储）。"""
    from agent_hub.workers import SESSION_TAG
    argv = _strip_resume(meta["argv"])
    tag = f"{SESSION_TAG} {meta.get('agent_root') or meta['id']}"
    try:
        out = subprocess.run([*argv[:argv.index("chat") + 1], "--list-sessions", "-f", "json"],
                             cwd=meta.get("run_dir") or meta["cwd"], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL, check=strict).stdout
        groups = json.loads(out[out.find("["):]) if "[" in out else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(groups, list) or any(not isinstance(g, dict) or not isinstance(g.get("sessions") or [], list)
                                           for g in groups):
        return None
    sessions = [s for g in groups for s in g.get("sessions") or []]
    if any(not isinstance(s, dict) or not isinstance(s.get("title") or "", str) for s in sessions):
        return None
    if strict:
        matches = [s.get("sessionId") for s in sessions if (s.get("title") or "").startswith(f"【{tag}】")]
        return matches[0] if len(matches) == 1 and isinstance(matches[0], str) else None
    for s in sessions:
        if tag in (s.get("title") or ""):
            return s.get("sessionId")
    # 兼容加标记之前的任务：标题以“目标项目目录：<cwd>”开头且包含任务开头的文字；取最近的一个
    head = " ".join(meta.get("prompt", "").split())[:15]
    prefix = f"目标项目目录：{meta['cwd']} "
    cands = [s for s in sessions if (s.get("title") or "").startswith(prefix) and head and head in (s.get("title") or "")]
    cands.sort(key=lambda s: s.get("updatedAt") or "", reverse=True)
    return cands[0].get("sessionId") if cands else None
