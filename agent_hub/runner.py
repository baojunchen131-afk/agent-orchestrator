"""独立的后台进程：执行一个任务目录里描述的命令，并写回结果。

由 hub.delegate 以新会话（start_new_session）启动，因此 MCP server 重启
不会打断正在运行的 worker。用法：python -m agent_hub.runner <task_dir>
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

KILL_GRACE_S = 10


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def stop_group(proc: subprocess.Popen) -> None:
    """先 SIGTERM 整个进程组，宽限期后 SIGKILL，确保 worker 的子进程一起退出。"""
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def run(task_dir: Path) -> int:
    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    stdin_file = task_dir / "stdin.txt"
    started = time.time()
    cancelled = False
    proc: subprocess.Popen | None = None

    def on_cancel(signum, frame):  # noqa: ARG001
        nonlocal cancelled
        cancelled = True
        if proc is not None:
            stop_group(proc)

    # 先装好处理器再写 pid：hub 只有读到 pid 才会发取消信号，这样信号不会落在空窗期
    signal.signal(signal.SIGTERM, on_cancel)
    (task_dir / "runner.pid").write_text(str(os.getpid()))

    with (
        open(task_dir / "stdout.log", "wb") as out,
        open(task_dir / "stderr.log", "wb") as err,
        open(stdin_file if stdin_file.exists() else os.devnull, "rb") as inp,
    ):
        try:
            proc = subprocess.Popen(
                meta["argv"], cwd=meta.get("run_dir") or meta["cwd"], stdin=inp, stdout=out, stderr=err, start_new_session=True
            )
        except OSError as exc:
            if meta.get("agent_file"):
                Path(meta["agent_file"]).unlink(missing_ok=True)
            write_json(task_dir / "result.json", {
                "status": "failed", "exit_code": None, "error": f"无法启动 worker: {exc}",
                "duration_s": 0, "finished_at": time.time(),
            })
            return 1

        if cancelled:  # 取消信号在 worker 启动前到达
            stop_group(proc)
        # 用墙上时间判断截止：proc.wait(timeout) 基于 monotonic 时钟，macOS 睡眠期间不计时，
        # 长任务会远超设定的超时。每次最多等 5 秒，醒来后立即按实际时间判断。
        deadline = started + meta["timeout_s"]
        timed_out = False
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                stop_group(proc)
                exit_code, timed_out = proc.returncode, True
                break
            try:
                exit_code = proc.wait(timeout=min(remaining, 5))
                break
            except subprocess.TimeoutExpired:
                continue

    if cancelled:
        status = "cancelled"
    elif timed_out:
        status = "timeout"
    else:
        status = "succeeded" if exit_code == 0 else "failed"
    result = {
        "status": status, "exit_code": exit_code,
        "duration_s": round(time.time() - started, 1), "finished_at": time.time(),
    }
    # 未登录时 worker 可能以退出码 0 结束但没有产出，此时按失败处理
    if status == "succeeded" and _auth_failed(task_dir):
        result["status"] = "failed"
        result["error"] = "worker 未登录或凭据无效（Authentication required），请先登录"
    if meta.get("agent_file"):
        # 本任务专用的 agent 配置只在运行期间需要；保留一份副本在任务目录里便于事后查看权限
        agent = Path(meta["agent_file"])
        try:
            (task_dir / "agent.json").write_bytes(agent.read_bytes())
            agent.unlink()
        except OSError:
            pass
    if meta.get("worker") == "kiro" and status == "succeeded":
        # 独立审查：用另一个模型家族、新的上下文看 diff；失败只记录原因，不影响 Kiro 任务本身的状态
        try:
            from agent_hub import hub
            from agent_hub.config import load_settings
            result.update(hub.start_review(task_dir.name, load_settings()))
        except Exception as exc:  # noqa: BLE001  审查出错不能让结果写不出来
            result["review_skipped"] = f"启动审查出错: {exc}"
    if meta.get("worker") == "kiro":
        # 主控结束（包括超时、取消）后，它派出的子任务不应继续无人看管地运行
        stopped = _stop_children(task_dir)
        if stopped:
            result["cancelled_children"] = stopped
    write_json(task_dir / "result.json", result)
    return 0


def _stop_children(task_dir: Path) -> list[str]:
    stopped = []
    for child in task_dir.parent.iterdir():
        if not child.is_dir() or child == task_dir or (child / "result.json").exists():
            continue
        try:
            child_meta = json.loads((child / "meta.json").read_text(encoding="utf-8"))
            if child_meta.get("parent_id") != task_dir.name:
                continue
            os.kill(int((child / "runner.pid").read_text()), signal.SIGTERM)
            stopped.append(child.name)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    return stopped


def _auth_failed(task_dir: Path) -> bool:
    try:
        stdout = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
        stderr = (task_dir / "stderr.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return not stdout.strip() and "authentication required" in stderr.lower()


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
