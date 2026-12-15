"""独立审查：Kiro 任务结束后，用另一个模型家族（默认 claude-bailian）在新的上下文里审查改动。

审查员只看到：原始任务、目标目录、git diff 和新增文件列表。看不到 Kiro 的推理过程和汇报，
避免被实现者的说法带着走。审查员只读（见 workers.REVIEW_ALLOWED），目标是找出不通过的证据。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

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


def _changed_files(cwd: Path) -> list[str]:
    out = _git(cwd, "status", "--porcelain", "--untracked-files=all", "--", ".")
    return sorted(line[3:] for line in out.splitlines() if len(line) > 3)


def baseline(cwd: Path) -> dict | None:
    """派发 Kiro 任务时记录：git 根目录、HEAD、当时已经有改动的文件（审查时排除）。不是 git 仓库返回 None。"""
    try:
        root = _git(cwd, "rev-parse", "--show-toplevel").strip()
        head = _git(cwd, "rev-parse", "HEAD").strip()
        return {"root": root, "head": head, "dirty_before": _changed_files(cwd)}
    except (OSError, subprocess.SubprocessError):
        return None


def collect_changes(cwd: Path, base: dict) -> dict:
    """返回 {files, untracked, diff, truncated}。files 只含 Kiro 任务期间新出现改动的文件。"""
    before = set(base.get("dirty_before") or [])
    status = _git(cwd, "status", "--porcelain", "--untracked-files=all", "--", ".")
    files, untracked = [], []
    for line in status.splitlines():
        if len(line) <= 3:
            continue
        path = line[3:]
        if path in before or _is_artifact(path):
            continue
        files.append(path)
        if line.startswith("??"):
            untracked.append(path)
    committed = _git(cwd, "diff", "--name-only", base["head"], "HEAD", "--", ".").split()
    files = sorted(set(files) | {f for f in committed if f not in before and not _is_artifact(f)})
    tracked = [f for f in files if f not in untracked]
    diff = _git(cwd, "diff", base["head"], "--", *tracked) if tracked else ""
    truncated = len(diff) > MAX_DIFF_CHARS
    return {"files": files, "untracked": untracked, "diff": diff[:MAX_DIFF_CHARS], "truncated": truncated}


def build_prompt(task: str, cwd: Path, base: dict, changes: dict) -> str:
    untracked = "\n".join(f"- {f}" for f in changes["untracked"]) or "（无）"
    note = ("\n（diff 超过长度上限已截断，其余部分用 `git diff " + base["head"][:12] + " -- <文件>` 查看）"
            if changes["truncated"] else "")
    return f"""你是独立代码审查员。另一个 agent 刚刚按下面的任务修改了代码，你看不到它的思路和汇报，只看结果。
你的目标是找出不通过的证据，而不是证明它没问题。不要修改任何文件（你也没有写权限）。

## 原始任务
{task.strip()}

## 目标目录
{cwd}
基线提交：{base["head"]}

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
4. 如果项目有测试，运行它（允许 pytest / unittest / npm test / go test / cargo test），把结果写进 evidence。

## 规则
- 每个问题必须附可复现的证据：文件和行号、你运行的命令及输出。没有证据的怀疑不要写成问题。
- severity：high（任务没完成、会出错、安全问题）、medium（明显缺陷但不影响主要功能）、low（风格、建议）。
- 没有发现 high / medium 问题时 verdict 才能是 pass。
- needs_human：问题需要用户决定才能处理时为 true（需求本身不明确或互相矛盾、要在几种方案里取舍、涉及删除数据或改外部系统等）；
  agent 能自己修好的问题为 false。needs_human 为 true 的问题不会交给 agent 自动修复，而是记录下来等用户决定。

最后输出一个 json 代码块（只输出一个），格式：
```json
{{"verdict": "pass 或 fail", "summary": "一两句结论",
  "issues": [{{"severity": "high|medium|low", "file": "路径", "line": 0, "problem": "问题", "evidence": "证据：命令和输出或代码片段", "needs_human": false}}]}}
```
"""
