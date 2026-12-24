"""派发前给目标仓库存恢复点，任务结束后检查仓库有没有被意外改动。

快照方式：用临时索引（GIT_INDEX_FILE）把当前工作区全部内容（已跟踪 + 未跟踪，遵守 .gitignore）写成一个提交对象，
挂在 refs/agent-hub/snapshots/<task_id>。不碰工作区、不碰真实的暂存区、不改分支。

结束后检查：
- 分支被切换（或变成 detached HEAD）
- 原来的 HEAD 不再是当前 HEAD 的祖先（reset / rebase 丢了提交）
- 派发前就有未提交改动的文件被改动或删除（这些是用户自己的工作，agent 本不该碰）
发现问题时给出恢复命令（git restore --source=<快照> / git switch / git reset），由用户决定是否执行。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

REF_PREFIX = "refs/agent-hub/snapshots/"
KEEP = 30  # 每个仓库保留最近多少个快照


def _git(cwd: Path, *args: str, env: dict | None = None, check: bool = True) -> str:
    out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=60,
                         stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})
    if check and out.returncode != 0:
        raise subprocess.CalledProcessError(out.returncode, args, out.stdout, out.stderr)
    return out.stdout


def _branch(cwd: Path) -> str:
    return _git(cwd, "symbolic-ref", "-q", "--short", "HEAD", check=False).strip()  # 空串表示 detached


def _dirty_files(cwd: Path) -> list[str]:
    out = _git(cwd, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".")
    files, parts = [], out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        if len(entry) > 3:
            files.append(entry[3:])
            if entry[0] in "RC":  # 重命名 / 复制：下一项是原路径
                i += 1
        i += 1
    return sorted(set(files))


def take(cwd: Path, task_id: str) -> dict | None:
    """存快照。不是 git 仓库或没有提交时返回 None。"""
    try:
        top = Path(_git(cwd, "rev-parse", "--show-toplevel").strip())
        head = _git(cwd, "rev-parse", "HEAD").strip()
    except (OSError, subprocess.SubprocessError):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(top, "read-tree", head, env=env)
        _git(top, "add", "-A", env=env)
        tree = _git(top, "write-tree", env=env).strip()
    commit = _git(top, "commit-tree", tree, "-p", head, "-m", f"agent-hub 快照 {task_id}",
                  env={"GIT_AUTHOR_NAME": "agent-hub", "GIT_AUTHOR_EMAIL": "agent-hub@localhost",
                       "GIT_COMMITTER_NAME": "agent-hub", "GIT_COMMITTER_EMAIL": "agent-hub@localhost"}).strip()
    ref = REF_PREFIX + task_id
    _git(top, "update-ref", ref, commit)
    _prune(top)
    dirty = _dirty_files(cwd)
    rel = os.path.relpath(Path(cwd).resolve(), top.resolve())  # /var → /private/var 之类的链接要先解析
    files = {}
    for f in dirty:  # 记下派发前每个未提交文件在快照里的 blob，结束后比较
        path_in_repo = f if rel == "." else f"{rel}/{f}"
        blob = _git(top, "rev-parse", f"{commit}:{path_in_repo}", check=False).strip()
        files[f] = blob or None  # None：派发前就已删除的文件
    return {"root": str(top), "branch": _branch(cwd), "head": head, "commit": commit, "ref": ref, "files": files}


def _prune(top: Path) -> None:
    refs = _git(top, "for-each-ref", "--sort=-committerdate", "--format=%(refname)", REF_PREFIX).split()
    for old in refs[KEEP:]:
        _git(top, "update-ref", "-d", old, check=False)


def check(cwd: Path, snap: dict) -> dict:
    """返回 {warnings: [...], restore: [...]}；没有问题时两个列表都为空。"""
    warnings, restore = [], []
    if not cwd.is_dir():
        return {"warnings": [f"目标目录 {cwd} 已不存在"], "restore": []}
    try:
        branch = _branch(cwd)
        head = _git(cwd, "rev-parse", "HEAD").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return {"warnings": [f"读取仓库状态失败: {exc}"], "restore": []}
    if branch != snap["branch"]:
        now = branch or f"detached HEAD（{head[:8]}）"
        warnings.append(f"分支从 {snap['branch'] or 'detached HEAD'} 变成了 {now}")
        if snap["branch"]:
            restore.append(f"git -C {cwd} switch {snap['branch']}")
    ancestor = subprocess.run(["git", "-C", str(cwd), "merge-base", "--is-ancestor", snap["head"], head],
                              capture_output=True, timeout=30).returncode == 0
    if not ancestor and branch == snap["branch"]:
        warnings.append(f"原来的提交 {snap['head'][:8]} 不在当前分支历史里了（reset / rebase / amend）")
        restore.append(f"git -C {cwd} reset --keep {snap['head']}   # 先确认当前提交已不需要")
    changed = []
    for f, blob in (snap.get("files") or {}).items():
        p = cwd / f
        now = _git(cwd, "hash-object", "--", f, check=False).strip() if p.is_file() else None
        if now != blob:
            changed.append(f)
    if changed:
        shown = "、".join(changed[:8]) + (f" 等 {len(changed)} 个" if len(changed) > 8 else "")
        warnings.append(f"派发前就有未提交改动的文件被改动或删除：{shown}")
        restore.append(f"git -C {cwd} restore --source={snap['commit'][:12]} -- " + " ".join(f"'{f}'" for f in changed[:20]))
    return {"warnings": warnings, "restore": restore}
