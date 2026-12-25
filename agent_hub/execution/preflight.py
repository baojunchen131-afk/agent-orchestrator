"""Plan3 A3：派发前的权限与环境预检。只读，不创建目录、不启动进程、不写 Git 对象。

与 orchestration/launch 的实际规则一致：
- Kiro 主控的可写范围：kiro_write_scope=target 时只有目标项目目录；allowed 时为全部 allowed_roots。
  （launch 在主控项目与工作目录不一致时会强制收窄为 target，预检按同样规则。）
- 受保护目录、只读参考目录任何 Agent 都不能写；路径先解析符号链接和 ..，防止越界。
- 系统沙箱开启时，可写范围就是上面的列表，Agent 无法自行扩大。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from . import sandbox

# 受保护目录由调用方传入（config.protected_dirs），本模块不导入配置层，避免形成导入环。


def _resolve(path: str | Path) -> Path:
    """规范化路径：解析符号链接与 ..；不存在的部分保留在已存在的最近上级之后。"""
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        raise ValueError(f"必须是绝对路径：{path}")
    # 已存在的部分用 resolve 解析符号链接；不存在的尾部不能含 ..，否则会在字面上越界
    resolved = p.resolve()
    if resolved.exists():
        return resolved
    p = Path(os.path.normpath(p))
    existing, rest = p, []
    while not existing.exists() and existing != existing.parent:
        rest.append(existing.name)
        existing = existing.parent
    return existing.resolve().joinpath(*reversed(rest))


def _inside(path: Path, roots) -> Path | None:
    for root in roots:
        root = Path(root)
        if path == root or path.is_relative_to(root):
            return root
    return None


def writable_roots(settings, project: Path, scoped: bool = True) -> list[Path]:
    """该主控任务实际可写的目录（与 launch 中沙箱可写范围一致）。scoped 表示受 kiro_write_scope 约束的 Kiro 主控。"""
    if not scoped or settings.kiro_write_scope == "target":
        return [project]
    roots = [Path(r).resolve() for r in settings.allowed_roots]
    return roots if any(project.is_relative_to(r) for r in roots) else [*roots, project]


def check(settings, project: str | Path, needed=(), scoped: bool = True, *, protected=()) -> dict:
    """返回 {ok, checks:[{name, ok, detail}], writable, missing}。needed 是任务需要写入的目录。"""
    checks, missing = [], []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return ok

    try:
        root = _resolve(project)
    except ValueError as exc:
        add("目标项目目录", False, str(exc))
        return {"ok": False, "checks": checks, "writable": [], "missing": list(needed)}
    add("目标项目目录存在", root.is_dir(), str(root))
    from ..workspace import managed
    usable = (*settings.allowed_roots, *managed.writable_roots(settings))
    add("位于允许的工作目录内", _inside(root, usable) is not None and managed.kind_of(settings, root) != "archive",
        "允许：" + "、".join(str(r) for r in usable))
    protected = [Path(p) for p in protected]
    hit = _inside(root, protected)
    add("不在受保护目录内", hit is None, f"受保护：{hit}" if hit else "")
    git = shutil.which("git") and subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                                                 capture_output=True, text=True, timeout=10).returncode == 0 \
        if root.is_dir() else False
    checks.append({"name": "Git 仓库", "ok": True, "detail": "是" if git else "否（不会做独立审查和工作树隔离）"})
    roots = writable_roots(settings, root, scoped)
    for raw in needed:
        try:
            path = _resolve(raw)
        except ValueError as exc:
            missing.append(str(raw))
            add(f"可写：{raw}", False, str(exc))
            continue
        reason = ""
        if _inside(path, protected):
            reason = "位于受保护目录"
        elif _inside(path, settings.read_only_roots):
            reason = "位于只读参考目录"
        elif managed.kind_of(settings, path) == "archive":
            reason = "位于千机历史归档目录（只读）"
        elif _inside(path, usable) is None:
            reason = "不在允许的工作目录内"
        elif _inside(path, roots) is None:
            reason = ("Kiro 只能写目标项目目录（kiro_write_scope=target）" if settings.kiro_write_scope == "target"
                      else "不在可写范围内")
        if not reason:  # 配置允许后再看文件系统权限：最近的已存在上级目录必须对当前用户可写
            probe = path
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            if not os.access(probe, os.W_OK):
                reason = f"文件系统权限：{probe} 不可写"
        if reason:
            missing.append(str(raw))
        add(f"可写：{raw}", not reason, reason or "可写")
    if scoped and settings.kiro_sandbox and sandbox.available():
        checks.append({"name": "系统沙箱", "ok": True, "detail": "已开启，可写范围按上述目录限制"})
    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks, "writable": [str(r) for r in roots], "missing": missing}


def fingerprint(settings, protected=()) -> dict:
    """影响可写范围的配置项，用于比较“配置是否已变化”。"""
    return {"kiro_write_scope": settings.kiro_write_scope,
            "allowed_roots": sorted(str(r) for r in settings.allowed_roots),
            "protected_roots": sorted(str(p) for p in protected),
            "read_only_roots": sorted(str(r) for r in settings.read_only_roots),
            "kiro_sandbox": bool(settings.kiro_sandbox),
            "agentpilot_root": str(getattr(settings, "agentpilot_root", None) or "")}
