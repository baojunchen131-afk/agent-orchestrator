"""配置页面的策略文件读写：<home>/routing.json 与 <home>/budgets.json。

revision 是文件原始字节的 sha256（缺失时为 "absent"）。写入在跨进程锁内比较 revision，
校验通过后用临时文件 + rename 原子替换；任何错误都不会改动已有文件。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import budgets, routing

ABSENT = "absent"
VALIDATORS = {"routing": routing.validate, "budgets": budgets.validate}


class ConflictError(ValueError):
    """revision 不匹配：文件已被其他人修改。"""


def _path(settings, kind: str) -> Path:
    if kind not in VALIDATORS:
        raise ValueError("kind 只能是 routing 或 budgets")
    return settings.home / f"{kind}.json"


def _revision(raw: bytes | None) -> str:
    return ABSENT if raw is None else hashlib.sha256(raw).hexdigest()


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _parse(kind: str, raw: bytes | None) -> dict:
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{kind}.json 无法解析: {exc}") from exc
    return VALIDATORS[kind](data)


@contextmanager
def _lock(settings, kind: str):
    settings.home.mkdir(parents=True, exist_ok=True)
    with open(settings.home / f".{kind}.json.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _atomic_write(path: Path, raw: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def get(settings, kind: str) -> dict:
    path = _path(settings, kind)
    raw = _read(path)
    return {"value": _parse(kind, raw), "revision": _revision(raw)}


def put(settings, kind: str, body: dict) -> dict:
    path = _path(settings, kind)
    if not isinstance(body, dict) or set(body) != {"value", "revision"}:
        raise ValueError("请求体必须只包含 value 和 revision")
    value, revision = body["value"], body["revision"]
    if not isinstance(value, dict):
        raise ValueError("value 必须是对象")
    if not isinstance(revision, str) or not revision:
        raise ValueError("revision 必须是非空字符串")
    VALIDATORS[kind](value)
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with _lock(settings, kind):
        current = _revision(_read(path))
        if current != revision:
            raise ConflictError(f"{kind}.json 已被修改，请刷新后重试")
        _atomic_write(path, raw)
    return {"value": value, "revision": _revision(raw)}
