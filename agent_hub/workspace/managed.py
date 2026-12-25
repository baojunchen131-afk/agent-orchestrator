"""Plan3 B1/B2：千机管理的工作目录（与正式项目目录分开）。

    <agentpilot_root>/
      development/   独立开发副本
      review/        独立审查副本
      acceptance/    验收项目
      temp/          临时产物
      archive/       历史归档（只读：不作为任何 Agent 的写入目标）

未配置 agentpilot_root 时全部函数返回空，派发规则与旧版本一致。这里只计算路径，不创建目录。
"""
from __future__ import annotations

from pathlib import Path

KINDS = ("development", "review", "acceptance", "temp", "archive")
WRITABLE_KINDS = ("development", "review", "acceptance", "temp")
KIND_NAMES = {"development": "开发副本", "review": "审查副本", "acceptance": "验收项目", "temp": "临时文件",
              "archive": "历史归档"}


def root(settings) -> Path | None:
    value = getattr(settings, "agentpilot_root", None)
    return Path(value) if value else None


def dir_for(settings, kind: str) -> Path | None:
    if kind not in KINDS:
        raise ValueError(f"未知的工作区用途: {kind}")
    base = root(settings)
    return base / kind if base else None


def writable_roots(settings) -> list[Path]:
    """可以作为派发工作目录的千机管理目录（不含 archive）。"""
    base = root(settings)
    return [base / k for k in WRITABLE_KINDS] if base else []


def registered_state(settings, path: Path) -> str | None:
    """路径所属登记工作区的状态（只读 workspaces.json）。"""
    import json
    try:
        items = json.loads((settings.home / "workspaces.json").read_text(encoding="utf-8")).get("items", {})
    except (OSError, ValueError):
        return None
    path = Path(path).resolve()
    for e in items.values():
        p = Path(e.get("path", "/nonexistent")).resolve()
        if path == p or path.is_relative_to(p):
            return e.get("state")
    return None


def kind_of(settings, path: Path) -> str | None:
    """路径属于哪个管理目录；不在千机工作根目录内返回 None。"""
    base = root(settings)
    if not base:
        return None
    path = Path(path).resolve()
    for kind in KINDS:
        d = base / kind
        if path == d or path.is_relative_to(d):
            return kind
    return "root" if path == base or path.is_relative_to(base) else None
