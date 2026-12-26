"""Plan3 B2/B3/B4：千机管理工作区的统一创建、登记、盘点、归档与恢复。

登记表在 <home>/workspaces.json（只记千机创建或明确登记的目录）。规则：
- 新目录只能建在 <agentpilot_root>/<kind>/ 下，名称唯一；不会建到正式 workspace。
- 区分独立 Git clone（method=clone）和普通目录（method=dir）；关联 Git worktree 仍由 workspace/__init__ 管理，这里不搬动。
- 盘点只读：Git 修改、本地独有提交、关联工作树、占用、最后使用时间。
- 归档：tar 打包（含 .git 和未跟踪文件）+ 清单与 SHA-256，校验后在临时目录试恢复；归档与删除原目录分别授权。
- 绝不按名称前缀或通配符删除；只处理登记表里的条目，且执行前重新核对状态。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from ..infrastructure.locking import exclusive_lock
from ..infrastructure.storage import atomic_write
from . import managed

METHODS = ("clone", "dir")
STATES = ("active", "released", "archived", "removed")
_SLUG = re.compile(r"[^A-Za-z0-9._-]+")


class WorkspaceError(ValueError):
    pass


def _file(settings) -> Path:
    return settings.home / "workspaces.json"


def _load(settings) -> dict:
    try:
        data = json.loads(_file(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("items"), dict) else {"items": {}}
    except FileNotFoundError:
        return {"items": {}}


def _save(settings, data) -> None:
    atomic_write(_file(settings), json.dumps(data, ensure_ascii=False, indent=2))


def _lock(settings):
    settings.home.mkdir(parents=True, exist_ok=True)
    return exclusive_lock(settings.home / "workspaces.lock")


def _git(cwd, *args, timeout=60):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout)


def create(settings, kind: str, *, source: str | None = None, method: str = "dir", purpose: str = "",
           main_id: str | None = None, task_id: str | None = None, name: str = "") -> dict:
    """在千机管理目录下新建唯一目录并登记。source 为 Git 仓库时 method=clone 做独立克隆。"""
    if kind not in managed.WRITABLE_KINDS:
        raise WorkspaceError(f"只能在 {'、'.join(managed.WRITABLE_KINDS)} 下新建工作区")
    if method not in METHODS:
        raise WorkspaceError("method 只能是 clone 或 dir")
    base = managed.dir_for(settings, kind)
    if base is None:
        raise WorkspaceError("尚未配置千机工作根目录（配置页“千机工作根目录”）")
    slug = _SLUG.sub("-", name or (Path(source).name if source else kind)).strip("-")[:40] or kind
    wid = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    path = base / f"{slug}-{wid}"
    commit = None
    if method == "clone":
        if not source or not (Path(source) / ".git").exists() and _git(source, "rev-parse", "--git-dir").returncode:
            raise WorkspaceError(f"来源不是 Git 仓库：{source}")
        base.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--", str(source), str(path)], capture_output=True, text=True, timeout=600)
        if done.returncode:
            raise WorkspaceError("克隆失败：" + done.stderr.strip()[-300:])
        commit = _git(path, "rev-parse", "HEAD").stdout.strip() or None
    else:
        path.mkdir(parents=True)
    entry = {"id": wid, "path": str(path), "kind": kind, "method": method, "source": str(source) if source else None,
             "purpose": purpose, "main_id": main_id, "task_id": task_id, "created_at": time.time(),
             "last_used": time.time(), "state": "active", "commit": commit, "history": []}
    with _lock(settings):
        data = _load(settings)
        data["items"][wid] = entry
        _save(settings, data)
    return entry


def get(settings, wid: str) -> dict:
    item = _load(settings)["items"].get(wid)
    if not item:
        raise WorkspaceError(f"工作区不存在：{wid}")
    return item


def _size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def inspect(path: Path) -> dict:
    """只读盘点：占用、最后修改、Git 状态、本地独有提交、关联工作树。"""
    path = Path(path)
    info = {"exists": path.is_dir(), "size": 0, "mtime": None, "git": False, "dirty": [], "unpushed": None,
            "worktrees": [], "linked_worktree": False}
    if not info["exists"]:
        return info
    info["size"] = _size(path)
    info["mtime"] = max((p.stat().st_mtime for p in [path, *path.glob("*")] if p.exists()), default=None)
    if _git(path, "rev-parse", "--git-dir").returncode:
        return info
    info["git"] = True
    info["linked_worktree"] = (path / ".git").is_file()
    info["dirty"] = [ln for ln in _git(path, "status", "--porcelain", "--untracked-files=all").stdout.splitlines() if ln][:50]
    remotes = _git(path, "remote").stdout.split()
    # 本地独有提交：不在任何远端分支上的提交（没有远端时，所有提交都算本地独有）
    log = _git(path, "log", "--oneline", "HEAD", "--not", "--remotes") if remotes else _git(path, "log", "--oneline", "HEAD")
    info["unpushed"] = len([ln for ln in log.stdout.splitlines() if ln]) if log.returncode == 0 else None
    info["remotes"] = remotes
    lines = _git(path, "worktree", "list", "--porcelain").stdout.splitlines()
    info["worktrees"] = [ln.split(" ", 1)[1] for ln in lines if ln.startswith("worktree ")][1:]
    return info


def _busy(settings, entry) -> str | None:
    """仍被任务使用的原因：关联任务运行中或等待人工；或任何运行中任务的工作目录在该工作区内。"""
    from ..tasks import query, repository
    path = Path(entry["path"]).resolve()
    for d in repository.iter_task_dirs(settings.home / "tasks"):
        meta = query.safe_meta(d)
        dirs = [Path(p).resolve() for p in (meta.get("cwd"), meta.get("project")) if isinstance(p, str) and p]
        if any(p == path or p.is_relative_to(path) for p in dirs) and query.status(d).get("status") == "running":
            return f"任务 {d.name} 正在该目录中运行"
    for tid in filter(None, (entry.get("task_id"), entry.get("main_id"))):
        if not repository.TASK_ID_RE.fullmatch(str(tid)):
            continue
        d = settings.home / "tasks" / tid
        if d.exists():
            st = query.status(d)
            if st.get("status") == "running":
                return f"关联任务 {tid} 正在运行"
            if st.get("needs_human"):
                return f"关联任务 {tid} 等待人工处理"
    return None


def assess(settings, entry) -> dict:
    """能否自动回收：只有系统创建、已结束、无依赖、无独有成果的工作区才可以；其余写明原因。"""
    info = inspect(Path(entry["path"]))
    reasons = []
    if entry.get("state") != "active" and entry.get("state") != "released":
        reasons.append(f"状态为 {entry.get('state')}")
    if not info["exists"]:
        reasons.append("目录不存在")
    if info["dirty"]:
        reasons.append(f"有 {len(info['dirty'])} 项未提交修改")
    if info["unpushed"]:
        reasons.append(f"有 {info['unpushed']} 个本地独有提交")
    if info["unpushed"] is None and info["git"]:
        reasons.append("无法确认提交是否已推送")
    if info["worktrees"] or info["linked_worktree"]:
        reasons.append("存在关联 Git 工作树")
    if info["exists"] and not info["git"] and info["size"] > 0:
        reasons.append("不是 Git 仓库，无法确认其中的成果是否已保存")
    busy = _busy(settings, entry)
    if busy:
        reasons.append(busy)
    if entry.get("keep"):
        reasons.append("已标记保留")
    return {"info": info, "reclaimable": not reasons, "reasons": reasons}


def listing(settings) -> list[dict]:
    return [dict(e, **assess(settings, e)) for e in sorted(_load(settings)["items"].values(), key=lambda e: e["created_at"])]


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MANIFEST_VERSION = 2


def _manifest(path: Path) -> dict:
    """完整清单（v2）：每个条目记录类型；普通文件记大小、执行位、流式 SHA-256；目录（含空目录）；
    符号链接（含指向目录的、悬空的）只记原始目标，不跟随遍历。特殊文件（设备、管道、套接字）直接阻断。
    不记录访问时间等无关字段。"""
    import stat
    entries = {}

    def walk(d: Path):
        with os.scandir(d) as it:
            for de in sorted(it, key=lambda x: x.name):
                full = Path(de.path)
                rel = str(full.relative_to(path))
                st = os.lstat(full)
                if stat.S_ISLNK(st.st_mode):
                    entries[rel] = {"type": "symlink", "target": os.readlink(full)}
                elif stat.S_ISDIR(st.st_mode):
                    entries[rel] = {"type": "dir"}
                    walk(full)
                elif stat.S_ISREG(st.st_mode):
                    entries[rel] = {"type": "file", "size": st.st_size, "exec": bool(st.st_mode & 0o111),
                                    "sha256": _digest(full)}
                else:
                    raise WorkspaceError(f"无法安全归档的特殊文件：{rel}")
    walk(path)
    return entries


def _manifest_diff(old: dict, new: dict) -> list[str]:
    """清单差异（新增、删除、类型或内容变化），最多列出 10 项。"""
    diff = [f"新增 {k}" for k in new.keys() - old.keys()] + [f"删除 {k}" for k in old.keys() - new.keys()]
    diff += [f"变化 {k}（{old[k].get('type')}→{new[k].get('type')}）" for k in old.keys() & new.keys() if old[k] != new[k]]
    return sorted(diff)[:10]


def _git_evidence(path: Path) -> dict | None:
    if not (path / ".git").exists():
        return None
    head = _git(path, "rev-parse", "HEAD")
    status = _git(path, "status", "--porcelain", "--untracked-files=all")
    return {"head": head.stdout.strip() if head.returncode == 0 else None,
            "status_sha256": hashlib.sha256(status.stdout.encode()).hexdigest() if status.returncode == 0 else None}


def preview(settings, wid: str) -> dict:
    """归档预览：返回状态与完整清单摘要；执行时据此核对预览之后没有变化。"""
    entry = get(settings, wid)
    path = Path(entry["path"])
    info = inspect(path)
    return {"dirty": info["dirty"], "unpushed": info["unpushed"], "size": info["size"],
            "manifest_sha256": hashlib.sha256(json.dumps(_manifest(path), sort_keys=True).encode()).hexdigest()}


def archive(settings, wid: str, *, confirm_state: dict | None = None) -> dict:
    """归档（不删除原目录）：打包、写清单、校验，在临时目录试恢复并核对清单。

    confirm_state：调用方在预览时看到的状态（inspect 的 dirty / unpushed / size），执行前重新核对，变化则拒绝。
    """
    with _lock(settings):
        data = _load(settings)
        entry = data["items"].get(wid)
        if not entry:
            raise WorkspaceError(f"工作区不存在：{wid}")
        src = Path(entry["path"])
        info = inspect(src)
        if not info["exists"]:
            raise WorkspaceError("目录不存在，无法归档")
        if info["linked_worktree"] or info["worktrees"]:
            raise WorkspaceError("存在关联 Git 工作树，需先释放或单独处理")
        if confirm_state is not None:
            keys = [k for k in ("dirty", "unpushed", "size") if k in confirm_state]
            changed = [k for k in keys if confirm_state[k] != info.get(k)]
            if "manifest_sha256" in confirm_state:
                now = hashlib.sha256(json.dumps(_manifest(src), sort_keys=True).encode()).hexdigest()
                if now != confirm_state["manifest_sha256"]:
                    changed.append("文件内容或结构")
            if changed:
                raise WorkspaceError("目录状态在预览后发生变化（" + "、".join(changed) + "），请重新预览")
        busy = _busy(settings, entry)
        if busy:
            raise WorkspaceError(busy)
        dest_dir = managed.dir_for(settings, "archive")
        if dest_dir is None:
            raise WorkspaceError("尚未配置千机工作根目录")
        dest_dir.mkdir(parents=True, exist_ok=True)
        tar_path, manifest_path = dest_dir / f"{src.name}.tar.gz", dest_dir / f"{src.name}.manifest.json"
        if tar_path.exists() or manifest_path.exists():
            raise WorkspaceError(f"归档文件已存在：{tar_path}")
        try:
            manifest = _manifest(src)
            with tarfile.open(tar_path, "w:gz") as tar:
                tar.add(src, arcname=src.name)
            if _manifest(src) != manifest:  # 打包过程中目录发生变化
                raise WorkspaceError("归档过程中目录发生变化，请稍后重试")
            record = {"manifest_version": MANIFEST_VERSION, "workspace": entry, "entries": manifest,
                      "tar": str(tar_path), "tar_sha256": _digest(tar_path), "created_at": time.time(),
                      "git": {k: info[k] for k in ("dirty", "unpushed")}, "git_evidence": _git_evidence(src),
                      "source_path": str(src), "source_inode": os.stat(src).st_ino}
            atomic_write(manifest_path, json.dumps(record, ensure_ascii=False, indent=2))
            verify(manifest_path)
        except BaseException:  # 打包或校验失败：清理本次写出的归档文件，原目录保持不动，可重试
            for f in (tar_path, manifest_path):
                f.unlink(missing_ok=True)
            raise
        entry.update(state="archived", archive=str(manifest_path), archived_at=time.time())
        entry["history"].append({"at": time.time(), "action": "archive", "archive": str(manifest_path)})
        _save(settings, data)
        return entry


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    for m in tar.getmembers():
        target = (dest / m.name).resolve()
        if not target.is_relative_to(dest.resolve()) or m.isdev():
            raise WorkspaceError(f"归档内容越界：{m.name}")
    tar.extractall(dest, filter="tar")


def verify(manifest_path: Path) -> dict:
    """校验归档：tar 摘要一致，在临时目录解包后文件清单与摘要逐一一致；Git 仓库能正常读取。"""
    try:
        record = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        tar_path = Path(record["tar"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WorkspaceError(f"归档清单缺失或损坏：{exc}") from exc
    if _digest(tar_path) != record["tar_sha256"]:
        raise WorkspaceError("归档文件摘要不一致")
    name = Path(record["workspace"]["path"]).name
    with tempfile.TemporaryDirectory(prefix="agentpilot-verify-") as tmp:
        with tarfile.open(tar_path, "r:gz") as tar:
            _safe_extract(tar, Path(tmp))
        restored = Path(tmp) / name
        if record.get("manifest_version") == MANIFEST_VERSION:
            diff = _manifest_diff(record["entries"], _manifest(restored))
            if diff:
                raise WorkspaceError("试恢复后的内容与归档清单不一致：" + "；".join(diff))
            ev = record.get("git_evidence")
            if ev and _git_evidence(restored) != ev:
                raise WorkspaceError("试恢复后的 Git 状态与归档时不一致")
        elif _legacy_manifest(restored) != record.get("files"):
            raise WorkspaceError("试恢复后的文件清单与归档清单不一致")
        if (restored / ".git").exists() and _git(restored, "rev-parse", "HEAD").returncode and _git(restored, "status").returncode:
            raise WorkspaceError("试恢复后的 Git 仓库不可读")
    return record


def _legacy_manifest(path: Path) -> dict:
    """旧版（v1）清单：只有普通文件摘要和部分符号链接，仅用于查看与恢复旧归档。"""
    files = {}
    for root, _, names in os.walk(path):
        for n in names:
            p = Path(root) / n
            if p.is_symlink():
                files[str(p.relative_to(path))] = "link:" + os.readlink(p)
            elif p.is_file():
                files[str(p.relative_to(path))] = _digest(p)
    return files


def remove_original(settings, wid: str, *, confirmed: bool = False) -> dict:
    """删除已归档工作区的原目录（单独授权）。删除前再校验一次归档并核对目录未变化。"""
    if confirmed is not True:
        raise WorkspaceError("删除原目录需要单独确认")
    with _lock(settings):
        data = _load(settings)
        entry = data["items"].get(wid)
        if not entry or entry.get("state") != "archived" or not entry.get("archive"):
            raise WorkspaceError("只能删除已归档并校验通过的工作区")
        if entry.get("keep"):
            raise WorkspaceError("工作区已标记保留，取消保留后才能删除")
        busy = _busy(settings, entry)
        if busy:
            raise WorkspaceError(busy)
        record = verify(Path(entry["archive"]))
        if record.get("manifest_version") != MANIFEST_VERSION:
            raise WorkspaceError("旧版归档清单不完整（不含目录、权限与符号链接信息），不能据此删除原目录，请重新归档")
        src = Path(entry["path"])
        root = managed.root(settings)
        if not root or not src.resolve().is_relative_to(root) or managed.kind_of(settings, src) not in managed.WRITABLE_KINDS:
            raise WorkspaceError("只能删除千机管理目录内登记的工作区")
        if src.exists():
            if src.is_symlink() or os.stat(src).st_ino != record.get("source_inode"):
                raise WorkspaceError("原目录已被替换，不是归档时登记的目录")
            diff = _manifest_diff(record["entries"], _manifest(src))
            if diff:
                raise WorkspaceError("原目录在归档后发生变化，请重新归档：" + "；".join(diff))
            info = inspect(src)
            if info["worktrees"] or info["linked_worktree"]:
                raise WorkspaceError("原目录存在关联 Git 工作树")
            if record.get("git_evidence") and _git_evidence(src) != record["git_evidence"]:
                raise WorkspaceError("原目录的 Git 状态在归档后发生变化，请重新归档")
        if src.exists():
            shutil.rmtree(src)
        entry.update(state="removed", removed_at=time.time())
        entry["history"].append({"at": time.time(), "action": "remove"})
        _save(settings, data)
        return entry


def restore(settings, wid: str, dest: str | None = None) -> dict:
    """从归档恢复到原位置（原位置必须不存在）或指定的管理目录。"""
    with _lock(settings):
        data = _load(settings)
        entry = data["items"].get(wid)
        if not entry or not entry.get("archive") or entry.get("state") not in ("archived", "removed"):
            raise WorkspaceError("只有已归档或已删除原目录的工作区可以恢复")
        record = verify(Path(entry["archive"]))
        target = Path(dest) if dest else Path(entry["path"])
        if managed.kind_of(settings, target) not in managed.WRITABLE_KINDS:
            raise WorkspaceError("只能恢复到千机管理目录（development / review / acceptance / temp）内")
        if target.exists():
            raise WorkspaceError(f"恢复位置已存在：{target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="agentpilot-restore-", dir=target.parent) as tmp:
            with tarfile.open(record["tar"], "r:gz") as tar:
                _safe_extract(tar, Path(tmp))
            os.replace(Path(tmp) / Path(entry["path"]).name, target)
        entry.update(state="active", path=str(target), restored_at=time.time())
        entry["history"].append({"at": time.time(), "action": "restore", "path": str(target)})
        _save(settings, data)
        return entry


def keep(settings, wid: str, keep_flag: bool = True) -> dict:
    with _lock(settings):
        data = _load(settings)
        entry = data["items"].get(wid)
        if not entry:
            raise WorkspaceError(f"工作区不存在：{wid}")
        entry["keep"] = bool(keep_flag)
        _save(settings, data)
        return entry


def legacy_archives(settings) -> list[dict]:
    """只读列出 archive/ 下历史迁移批次（manifest.json 含 repositories）。不计算占用、不修改任何文件。"""
    base = managed.dir_for(settings, "archive")
    out = []
    if not base or not base.is_dir():
        return out
    for manifest in sorted(base.glob("*/manifest.json")):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out.append({"batch": manifest.parent.name, "error": "清单无法读取"})
            continue
        repos = data.get("repositories") if isinstance(data, dict) else None
        if not isinstance(repos, dict):
            continue
        present = sum((manifest.parent / name).exists() for name in repos)
        out.append({"batch": manifest.parent.name, "source": data.get("source"), "repositories": len(repos),
                    "present": present, "manifest": str(manifest)})
    return out
