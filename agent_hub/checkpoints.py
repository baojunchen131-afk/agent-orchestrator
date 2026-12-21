"""C6 恢复引擎：把主控派发前 / 送审前的仓库快照恢复到 Hub 私有的新目录，不动原项目。

恢复点来自主控 meta.snapshot（派发前，标识 task_id）和 result.final_snapshot（送审前，标识 task_id+'-final'）。
只读源仓库：git 只用 rev-parse / ls-tree / ls-files / cat-file 这类不跑钩子、过滤器的底层命令，
并关闭全局/系统配置、fsmonitor、钩子与可选锁；文件内容由 Hub 自己写出，不 checkout。
符号链接、子模块、.git 路径一律跳过，写入时不跟随链接、不覆盖已有文件。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import hub, snapshot

FINAL = "-final"
STAGES = {"before": "派发前", "final": "送审前"}
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
PREVIEW_TTL = 10 * 60
MAX_FILES = 200_000
SHOW_FILES = 1000
_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_LITERAL_PATHSPECS": "1",
        "GIT_NO_LAZY_FETCH": "1", "GIT_PAGER": "cat", "GIT_EXTERNAL_DIFF": ""}
_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, "-c", "core.untrackedCache=false",
         "-c", "protocol.allow=never", "-c", "core.sshCommand=false", "--no-pager")


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**env, **_ENV}


def _git(cwd, *args, binary=False):
    try:
        out = subprocess.run(["git", *_SAFE, "-C", str(cwd), *args], capture_output=True, timeout=120,
                             stdin=subprocess.DEVNULL, env=_env())
    except (OSError, subprocess.SubprocessError) as exc:
        raise hub.HubError(f"读取仓库失败：{exc}") from exc
    if out.returncode != 0:
        raise hub.HubError("读取仓库失败：" + out.stderr.decode(errors="replace").strip()[:300])
    return out.stdout if binary else out.stdout.decode(errors="surrogateescape")


# ---------- 恢复点列表与报告 ----------

def _valid_snap(snap, point_id):
    return (isinstance(snap, dict) and isinstance(snap.get("commit"), str) and SHA_RE.match(snap["commit"])
            and snap.get("ref") == snapshot.REF_PREFIX + point_id and isinstance(snap.get("root"), str)
            and Path(snap["root"]).is_absolute())


def _points(row, records):
    """(point_id, stage_key, attempt_id, snap, created_at)，只取本主任务的主控记录。"""
    out = []
    for attempt in row.get("attempts") or []:
        tid = attempt.get("task_id")
        if attempt.get("role") != "lead" or not isinstance(tid, str) or not hub.TASK_ID_RE.match(tid):
            continue
        meta, result = records.get(tid, ({}, {}))
        meta, result = meta or {}, result or {}
        snap = meta.get("snapshot")
        if _valid_snap(snap, tid):
            out.append((tid, "before", tid, snap, meta.get("created_at")))
        final = result.get("final_snapshot")
        if _valid_snap(final, tid + FINAL):
            out.append((tid + FINAL, "final", tid, final, result.get("finished_at") or meta.get("created_at")))
    return out


def list_points(row, records):
    """row.checkpoints：[{task_id, stage, branch, commit, created_at}]，按时间正序。"""
    items = [{"task_id": pid, "stage": STAGES[st], "branch": str(snap.get("branch") or ""),
              "commit": snap["commit"], "created_at": at if isinstance(at, (int, float)) else None}
             for pid, st, _, snap, at in _points(row, records)]
    items.sort(key=lambda p: (p["created_at"] or 0, p["task_id"]))
    return items


# ---------- 校验 ----------

def _records(settings, row):
    root = settings.home / "tasks"
    return {a["task_id"]: (hub._safe_meta(root / a["task_id"]), hub._status(root / a["task_id"]))
            for a in row.get("attempts") or [] if hub.TASK_ID_RE.match(a.get("task_id") or "")}


def _within(path, root):
    return path == root or path.is_relative_to(root)


def _resolve(settings, main_id, point_id):
    from . import main_detail
    if not isinstance(main_id, str) or not hub.TASK_ID_RE.fullmatch(main_id):
        raise hub.HubError("主任务标识无效")
    if not isinstance(point_id, str) or not hub.TASK_ID_RE.match(point_id.removesuffix(FINAL)):
        raise hub.HubError("恢复点标识无效")
    row = main_detail.find(settings, main_id)
    records = _records(settings, row)
    point = next((p for p in _points(row, records) if p[0] == point_id), None)
    if point is None:
        raise hub.HubError("恢复点不存在或不属于该主任务")
    pid, stage, tid, snap, _ = point
    meta = records[tid][0]
    if not isinstance(meta.get("cwd"), str) or not meta["cwd"]:
        raise hub.HubError("主控记录缺少项目目录")
    cwd = hub.resolve_cwd(meta["cwd"], settings)  # allowed_roots 校验
    root = Path(snap["root"]).resolve()
    if not root.is_dir() or not _within(cwd, root):
        raise hub.HubError("快照仓库与主控项目目录不一致")
    top = Path(_git(cwd, "rev-parse", "--show-toplevel").strip()).resolve()
    if top != root:
        raise hub.HubError("项目目录当前所在仓库与快照仓库不一致")
    try:
        got = _git(root, "show-ref", "--verify", "--hash", snap["ref"]).strip()
    except hub.HubError:
        got = ""
    if got != snap["commit"]:
        raise hub.HubError("快照引用已被移动或删除，与记录的提交不一致")
    kind = _git(root, "cat-file", "-t", snap["commit"]).strip()
    if kind != "commit":
        raise hub.HubError("快照对象不是提交")
    rel = cwd.relative_to(root).as_posix()
    spec = f"{snap['commit']}^{{tree}}" if rel == "." else f"{snap['commit']}:{rel}"
    try:
        tree = _git(root, "rev-parse", "--verify", "-q", spec).strip()
    except hub.HubError:
        raise hub.HubError("快照中不存在项目目录") from None
    if _git(root, "cat-file", "-t", tree).strip() != "tree":
        raise hub.HubError("快照中的项目目录不是目录")
    return {"main_id": main_id, "point": pid, "stage": STAGES[stage], "branch": str(snap.get("branch") or ""),
            "commit": snap["commit"], "ref": snap["ref"], "root": root, "cwd": cwd, "tree": tree}


def _safe_rel(path):
    parts = path.split("/")
    return (bool(path) and not path.startswith("/") and "\\" not in path and "\x00" not in path
            and all(p not in ("", ".", "..") and p.casefold() != ".git" for p in parts))


def _entries(root, tree):
    """快照中项目子树的普通文件 [(rel, mode, sha)]；跳过符号链接、子模块和不安全路径。"""
    files = []
    for item in _git(root, "ls-tree", "-r", "-z", "--full-tree", tree).split("\0"):
        if not item:
            continue
        head, _, path = item.partition("\t")
        mode, kind, sha = head.split(" ")
        if kind != "blob" or mode not in ("100644", "100755") or not _safe_rel(path):
            continue
        files.append((path, mode, sha))
        if len(files) > MAX_FILES:
            raise hub.HubError(f"恢复点文件超过 {MAX_FILES} 个，不支持在线恢复")
    files.sort()
    return files


def _fingerprint(info):
    """当前工作区（项目子树，含未跟踪未忽略文件）与快照引用的指纹，用于检测过期预览。"""
    cwd = info["cwd"]
    h = hashlib.sha256()
    h.update(_git(info["root"], "rev-parse", "-q", "--verify", "HEAD").encode())
    h.update(info["commit"].encode() + info["tree"].encode())
    listed = _git(cwd, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    for rel in sorted(set(p for p in listed if p)):
        try:
            st = os.lstat(cwd / rel)
            h.update(f"{rel}\0{st.st_mode}\0{st.st_size}\0{st.st_mtime_ns}:{st.st_ctime_ns}\0{st.st_ino}\n".encode(errors="surrogateescape"))
        except OSError:
            h.update(f"{rel}\0missing\n".encode(errors="surrogateescape"))
    return h.hexdigest()


# ---------- 预览令牌存储 ----------

def _store(settings):
    path = settings.home / "recovered"
    if path.is_symlink():
        raise hub.HubError("恢复目录不能是符号链接")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (path / ".previews").mkdir(mode=0o700, exist_ok=True)
    if (path / ".previews").is_symlink():
        raise hub.HubError("预览目录不能是符号链接")
    return path


@contextmanager
def _locked(store):
    fd = os.open(store / ".previews" / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _write_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def preview(settings, main_id, task_id):
    info = _resolve(settings, main_id, task_id)
    files = _entries(info["root"], info["tree"])
    if _within(settings.home.resolve() / "recovered", info["root"]):
        raise hub.HubError("恢复目录不能位于原仓库")
    store = _store(settings)
    token = secrets.token_urlsafe(32)
    state = {"main_id": main_id, "task_id": info["point"], "commit": info["commit"], "tree": info["tree"],
             "fingerprint": _fingerprint(info), "files": len(files), "created": time.time(), "path": None}
    with _locked(store):
        _write_json(store / ".previews" / f"{token}.json", state)
    return {"token": token, "files": [f[0] for f in files[:SHOW_FILES]], "total": len(files),
            "stage": info["stage"], "branch": info["branch"]}


# ---------- 恢复 ----------

def _cat(root, entries, dest):
    proc = subprocess.Popen(["git", *_SAFE, "-C", str(root), "cat-file", "--batch"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env())
    try:
        for rel, mode, sha in entries:
            proc.stdin.write(sha.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[0].decode() != sha or header[1] != b"blob":
                raise hub.HubError(f"读取快照对象失败：{rel}")
            size = int(header[2])
            target = dest
            for part in rel.split("/")[:-1]:
                target = target / part
                try:
                    os.mkdir(target, 0o700)
                except FileExistsError:
                    if not stat.S_ISDIR(os.lstat(target).st_mode):
                        raise hub.HubError(f"恢复路径冲突：{rel}") from None
            fd = os.open(target / rel.split("/")[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o700 if mode == "100755" else 0o600)
            with os.fdopen(fd, "wb") as fh:
                left = size
                while left:
                    chunk = proc.stdout.read(min(left, 1 << 20))
                    if not chunk:
                        raise hub.HubError(f"读取快照对象中断：{rel}")
                    fh.write(chunk)
                    left -= len(chunk)
            proc.stdout.read(1)
    finally:
        proc.stdin.close()
        proc.stdout.close()
        proc.wait(timeout=60)


def restore(settings, main_id, task_id, token):
    if not isinstance(token, str) or not TOKEN_RE.match(token):
        raise hub.HubError("预览令牌无效")
    store = _store(settings)
    path = store / ".previews" / f"{token}.json"
    with _locked(store):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise hub.HubError("预览令牌不存在，请重新预览") from None
        if state.get("main_id") != main_id or state.get("task_id") != task_id:
            raise hub.HubError("预览令牌与恢复点不匹配")
        done = state.get("path")
        if done:  # 重复确认：返回同一目录，不再写一次
            if Path(done).is_dir():
                return {"path": done}
            raise hub.HubError("此前恢复的目录已被移除，请重新预览")
        if time.time() - state.get("created", 0) > PREVIEW_TTL:
            raise hub.HubError("预览已过期，请重新预览")
        info = _resolve(settings, main_id, task_id)
        if info["commit"] != state["commit"] or info["tree"] != state["tree"]:
            raise hub.HubError("恢复点在预览后发生变化，请重新预览")
        if _fingerprint(info) != state["fingerprint"]:
            raise hub.HubError("预览后项目工作区有改动（含未跟踪文件），预览已过期，请重新预览")
        entries = _entries(info["root"], info["tree"])
        real = store.resolve()
        if _within(real, info["root"]):
            raise hub.HubError("恢复目录位于项目内，拒绝写入")
        name = f"{main_id}-{task_id}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        tmp = store / f".tmp-{name}"
        dest = store / name
        if os.path.lexists(dest):
            raise hub.HubError("恢复目录已存在，拒绝覆盖")
        os.mkdir(tmp, 0o700)
        try:
            _cat(info["root"], entries, tmp)
            os.rename(tmp, dest)  # dest 是新名字，不存在覆盖
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        state["path"] = str(dest.resolve())
        _write_json(path, state)
        return {"path": state["path"]}
