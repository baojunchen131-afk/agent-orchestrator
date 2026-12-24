"""任务仓库：路径校验、元数据读写、结果读写、任务枚举、PID 存活判断（可注入）。"""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from agent_hub.infrastructure.storage import atomic_write

TASK_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z]+-[0-9a-f]{6}$")
STATUSES = ("running", "succeeded", "failed", "timeout", "cancelled", "lost")


class RepositoryError(Exception):
    """仓库操作错误，对应 HubError 的仓库部分。"""


def pid_alive(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text())
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except (FileNotFoundError, ValueError, OverflowError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def validate_task_id(task_id: str) -> None:
    """校验任务编号格式，非法时抛 RepositoryError。"""
    if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id):
        raise RepositoryError(f"非法的 task_id: {task_id}")


def task_path(task_id: str, root: Path) -> Path:
    """返回任务目录，不存在时抛 RepositoryError。检查越界符号链接。"""
    validate_task_id(task_id)
    path = root / task_id
    if path.is_symlink():
        raise RepositoryError(f"任务目录符号链接越界或指向其他任务: {task_id}")
    if not path.is_dir():
        raise RepositoryError(f"任务不存在: {task_id}")
    return path


def create_task_dir(task_id: str, root: Path) -> Path:
    """仅创建新任务，禁止复用已有目录。"""
    validate_task_id(task_id)
    path = root / task_id
    path.mkdir(parents=True)
    return path


def _read_record(path: Path, strict: bool) -> dict:
    try:
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError(f"任务记录不能是符号链接: {path.name}")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"任务记录应为 JSON 对象: {path.name}")
        return record
    except (OSError, ValueError, RecursionError):
        if strict:
            raise
        return {}


def read_meta(task_dir: Path, strict: bool = True) -> dict:
    return _read_record(task_dir / "meta.json", strict)


def read_result(task_dir: Path, strict: bool = True) -> dict:
    return _read_record(task_dir / "result.json", strict)


def write_meta(task_dir: Path, meta: dict) -> None:
    """保留派发阶段在新目录中直接写入元数据的时点。"""
    if task_dir.is_symlink():
        raise RepositoryError("任务目录不能是符号链接")
    data = json.dumps(meta, ensure_ascii=False, indent=2)
    with (task_dir / "meta.json").open("x", encoding="utf-8") as stream:
        stream.write(data)


def write_result(task_dir: Path, result: dict) -> None:
    """原子写入 result.json。只接受终态（见 tasks/states.py）。"""
    if task_dir.is_symlink():
        raise RepositoryError("任务目录不能是符号链接")
    from .states import StateError, check_result
    try:
        check_result(result)
    except StateError as exc:
        raise RepositoryError(str(exc)) from exc
    if isinstance(result.get("error"), str):  # 错误原文可能带有命令行或环境中的凭据
        from ..errors import redact
        result = {**result, "error": redact(result["error"])}
    atomic_write(task_dir / "result.json", json.dumps(result, ensure_ascii=False, indent=2))


def iter_task_dirs(root: Path) -> Iterator[Path]:
    """只枚举真实任务目录。查询空仓库时不创建目录。"""
    if root.exists():
        for path in root.iterdir():
            if TASK_ID_RE.fullmatch(path.name) and not path.is_symlink() and path.is_dir():
                yield path


def list_task_dirs(root: Path, reverse: bool = True) -> list[Path]:
    return sorted(iter_task_dirs(root), reverse=reverse)


def read_pending(task_dir: Path) -> list:
    try:
        return json.loads((task_dir / "live-decisions.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def compute_status(task_dir: Path, *, probe: Callable[[Path], bool] = pid_alive) -> dict:
    """已发布的结果优先。未写入 PID 时保留原有的 30 秒启动宽限期。"""
    if task_dir.is_symlink():
        return {"status": "lost", "missing": task_dir.name}
    result = read_result(task_dir, strict=False)
    if result.get("status") in STATUSES:
        return result
    extra = {}
    if (task_dir / "live-decisions.json").exists() and not (task_dir / "cancel_requested").exists():
        questions = read_pending(task_dir)
        if questions:
            extra = {"needs_human": True, "hub_issues": questions}
    if (task_dir / "resumes.json").exists():
        try:
            extra["resumes"] = json.loads((task_dir / "resumes.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    pid_file = task_dir / "runner.pid"
    if not pid_file.exists():
        try:
            age = time.time() - task_dir.stat().st_mtime
        except FileNotFoundError:
            return {"status": "lost", "missing": task_dir.name}
        if age < 30:
            return {"status": "running", **extra}
    elif probe(pid_file):
        return {"status": "running", **extra}
    return {"status": "lost", **extra, "error": "runner 进程已退出但没有写结果，可能被强制终止"}
