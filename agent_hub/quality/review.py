"""独立审查：Kiro 任务结束后，用另一个模型家族（默认 claude-bailian）在新的上下文里审查改动。

审查员只看到：原始任务、目标目录、git diff 和新增文件列表。看不到 Kiro 的推理过程和汇报，
避免被实现者的说法带着走。审查员只读（见 workers.REVIEW_ALLOWED），目标是找出不通过的证据。
"""
from __future__ import annotations

import subprocess
import os
import tempfile
import hashlib
import json
from pathlib import Path

from ..workspace import current_commit

MAX_DIFF_CHARS = 120_000
# 运行产物，项目没有 .gitignore 时也会出现在 git status 里；不送审
ARTIFACT_PARTS = {"__pycache__", ".pytest_cache", "node_modules", ".venv", "venv", "dist", "build", ".mypy_cache", ".ruff_cache"}
ARTIFACT_SUFFIXES = (".pyc", ".pyo", ".class", ".o", ".so", ".DS_Store")


def _is_artifact(path: str) -> bool:
    parts = path.split("/")
    return any(p in ARTIFACT_PARTS for p in parts) or path.endswith(ARTIFACT_SUFFIXES)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=30,
                          stdin=subprocess.DEVNULL, check=True).stdout


def _untracked(cwd: Path) -> dict:
    paths = _git(cwd, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    result = {}
    for name in paths.split("\0"):
        if not name or _is_artifact(name):
            continue
        path = cwd / name
        if path.is_symlink():
            result[name] = "link:" + os.readlink(path)
        elif path.is_file():
            with path.open("rb") as f:
                result[name] = hashlib.file_digest(f, "sha256").hexdigest()
    return result


REVIEW_CONDITION = "存在代码改动且满足独立审查条件"


def skip_reason(review_mode: str, has_git_base: bool | None = None) -> str | None:
    """派发前就能确定的跳过终审原因（start_review 与派发预览共用）。has_git_base 为 None 表示还不知道。

    没有代码改动、读取改动失败、找不到不同家族裁判只能在任务结束后判断。
    """
    if review_mode == "off":
        return "独立审查已关闭"
    if has_git_base is False:
        return "目标目录不是 git 仓库，无法生成 diff"
    return None


def in_repo(cwd: Path) -> bool:
    """只读判断目录是否在 Git 仓库内（baseline 的第一步，不写对象）。"""
    try:
        _git(cwd, "rev-parse", "--show-toplevel")
        return True
    except (subprocess.CalledProcessError, OSError, subprocess.SubprocessError):
        return False


def baseline(cwd: Path) -> dict | None:
    try:
        root = _git(cwd, "rev-parse", "--show-toplevel").strip()
    except subprocess.CalledProcessError:
        return None
    head = current_commit(cwd)
    # Snapshot tracked working files, preserving the user's actual staging area.
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))

        def index(*args):
            return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                                  capture_output=True, text=True, timeout=60).stdout.strip()

        index_tree = _git(cwd, "write-tree").strip()
        index("read-tree", index_tree)
        if index("ls-files", "-z", "--", "."):
            index("add", "-u", "--", ".")
        tree = index("write-tree")
    return {"root": root, "head": head, "tree": tree, "index_tree": index_tree, "untracked": _untracked(cwd)}


def collect_changes(cwd: Path, base: dict) -> dict:
    tree = base.get("tree", base["head"])
    previous = base.get("untracked", {})
    current = _untracked(cwd)
    new = sorted(k for k in current if current[k] != previous.get(k))
    removed = sorted(previous.keys() - current.keys())
    args = ["diff", "--relative", "--no-renames", "--no-ext-diff", "--no-textconv"]
    def changes_since(*revision):
        names = _git(cwd, *args, "--name-only", "-z", *revision, "--", ".")
        files = [n for n in names.split("\0") if n and not _is_artifact(n)]
        patch = _git(cwd, "--literal-pathspecs", *args, *revision, "--", *files) if files else ""
        return files, patch

    tracked, diff = changes_since(tree)
    # 旧任务没有独立索引基线，不能把派发前已暂存的改动归给本轮。
    if base.get("index_tree"):
        staged, staged_diff = changes_since("--cached", base["index_tree"])
        tracked.extend(staged)
        if staged_diff and staged_diff != diff:
            diff += "\n暂存区相对派发时索引的改动：\n" + staged_diff
    if removed:
        diff += "\n原未跟踪文件已删除或纳入版本控制：" + repr(removed)
    content = [diff, {k: current[k] for k in new}, removed]
    return {"digest": hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest(),
            "files": sorted(set(tracked + new + removed)), "untracked": new,
            "diff": diff[:MAX_DIFF_CHARS], "truncated": len(diff) > MAX_DIFF_CHARS}


def build_prompt(task: str, cwd: Path, base: dict, changes: dict, acceptance: dict | None = None,
                 evidence: dict | None = None) -> str:
    from ..acceptance import review_section
    checklist = review_section(acceptance, evidence)
    untracked = "\n".join(f"- {f}" for f in changes["untracked"]) or "（无）"
    note = ("\n（diff 超过长度上限已截断，其余部分用 `git diff " + base.get("tree", base["head"])[:12] + " -- <文件>` 查看）"
            if changes["truncated"] else "")
    if base.get("index_tree"):
        note += f"（暂存区可用 git diff --cached {base['index_tree']} -- . 单独核对）"
    return f"""你是独立代码审查员。另一个 agent 刚刚按下面的任务修改了代码，你看不到它的思路和汇报，只看结果。
你的目标是找出不通过的证据，而不是证明它没问题。不要修改任何文件（你也没有写权限）。

## 原始任务
{task.strip()}
{checklist}
## 目标目录
{cwd}
基线树：{base.get("tree", base["head"])}

## 新增的未跟踪文件（diff 里不包含，请用 Read 查看）
{untracked}

## diff（相对基线）{note}
```diff
{changes["diff"] or "（只有新增文件）"}
```

## 要检查的
1. 任务里的每一条要求是否都实现了；有没有遗漏或做错的。
2. 有没有超出任务范围的改动。
3. 明显的 bug、边界条件、错误处理、安全问题（密钥泄露、注入、权限过大）。
4. 如果项目有测试，运行它，把结果写进 evidence。允许的命令：pytest、python3 -m pytest、.venv/bin/python -m pytest、
   .venv/bin/pytest、uv run pytest、python3 -m unittest、node --test、npm test、go test、cargo test，以及 git diff/log/show/status。
   每次只执行一条命令，不要加管道（| tail）、重定向（2>&1）、&&、env 前缀或 git -C，否则会被权限规则拒绝；
   在目标目录下直接运行即可。被拒绝时换成上面允许的写法，不要因此放弃运行测试。

## 规则
- 每个问题必须附可复现的证据：文件和行号、你运行的命令及输出。没有证据的怀疑不要写成问题。
- file 使用相对目标目录的精确路径，acceptance 写出问题对应的原始验收要求。无法定位时留空。
- severity：high（任务没完成、会出错、安全问题）、medium（明显缺陷但不影响主要功能）、low（风格、建议）。
- 没有发现 high / medium 问题时 verdict 才能是 pass。
- needs_human：问题需要用户决定才能处理时为 true（需求本身不明确或互相矛盾、要在几种方案里取舍、涉及删除数据或改外部系统等）；
  单纯的缓存文件、环境限制或测试未运行写入 summary，不单独列为人工决策。若确需授权，明确写出需要用户决定的问题。
  agent 能自己修好的问题为 false。needs_human 为 true 的问题不会交给 agent 自动修复，而是记录下来等用户决定。

最后输出一个 json 代码块（只输出一个），格式：
```json
{{"verdict": "pass 或 fail", "summary": "一两句结论",
  "issues": [{{"severity": "high|medium|low", "file": "路径", "line": 0, "problem": "问题", "acceptance": "对应验收要求", "evidence": "证据：命令和输出或代码片段", "needs_human": false}}]}}
```
"""
