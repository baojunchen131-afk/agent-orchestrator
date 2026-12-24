"""独立集成阶段：主控成功收尾后、独立审查前，统一检查子任务整合、仓库状态、构建和全量测试。

只读检查 Git：不切换分支、不暂存、不清理，失败时保留现场。结果写入 result["integration"]，
不记录命令参数，避免把命令里的秘密写进结果。
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

STATUSES = ("passed", "failed", "skipped")


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


def branch_of(cwd: Path) -> str | None:
    """当前分支名；detached HEAD 为空串；不是 Git 仓库返回 None。"""
    try:
        inside = _git(cwd, "rev-parse", "--is-inside-work-tree")
        if inside.returncode or inside.stdout.strip() != "true":
            return None
        return _git(cwd, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _conflicts(cwd: Path) -> list[str]:
    out = _git(cwd, "diff", "--name-only", "--relative", "--diff-filter=U", "-z")
    if out.returncode:
        raise ValueError("无法读取冲突状态")
    files = sorted({f for f in out.stdout.split("\0") if f})
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
        path = _git(cwd, "rev-parse", "--git-path", marker).stdout.strip()
        if path and (Path(path) if os.path.isabs(path) else cwd / path).exists():
            files.append(f"<{marker}>")
    return files


def _files(cwd: Path, base: dict | None) -> tuple[list[str], str | None]:
    """相对目标目录的改动文件（含未跟踪）及内容摘要。无基线的旧任务按 git status 列出。"""
    if base:
        from ..review import collect_changes
        changes = collect_changes(cwd, base)
        return changes["files"], changes["digest"]
    out = _git(cwd, "status", "--porcelain", "-z", "--untracked-files=all", "--", ".")
    if out.returncode:
        raise ValueError("无法读取文件差异")
    from ..review import _is_artifact
    files, parts, i = [], out.stdout.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        if len(entry) > 3:
            files.append(entry[3:])
            if entry[0] in "RC":
                i += 1
        i += 1
    top = _git(cwd, "rev-parse", "--show-toplevel").stdout.strip()
    rel = os.path.relpath(cwd.resolve(), Path(top).resolve()) if top else "."
    if rel != ".":  # porcelain 输出相对仓库根
        prefix = rel + "/"
        files = [f[len(prefix):] if f.startswith(prefix) else os.path.relpath(Path(top) / f, cwd) for f in files]
    files = sorted({f for f in files if not _is_artifact(f)})
    return files, None


def known_git(meta: dict) -> bool:
    """派发时已确认是 Git 项目（记录了仓库根、分支或基线）。"""
    return bool(meta.get("git_root") or meta.get("git_base")) or isinstance(meta.get("integration_branch"), str)


def repo_state(cwd: Path, meta: dict) -> dict | None:
    branch = branch_of(cwd)
    if branch is None:
        if known_git(meta):  # 派发时是 Git，现在读不到仓库，不能按非 Git 放行
            raise ValueError("无法读取 Git 仓库")
        return None
    files, digest = _files(cwd, meta.get("git_base"))
    return {"branch": branch, "conflicts": _conflicts(cwd), "files": files, "digest": digest}


def expected_branch(meta: dict) -> str | None:
    if isinstance(meta.get("integration_branch"), str):
        return meta["integration_branch"]
    snap = meta.get("snapshot")
    if isinstance(snap, dict) and isinstance(snap.get("branch"), str):
        return snap["branch"]
    return None  # 旧任务没有派发时的分支记录


def _repo_checks(state: dict, meta: dict) -> tuple[list[dict], str]:
    checks, errors = [], []
    want = expected_branch(meta)
    now = state["branch"] or "detached HEAD"
    if want is None:
        checks.append(_check("分支检查", "skipped", f"无派发时分支记录，当前为 {now}"))
    elif state["branch"] != want:
        checks.append(_check("分支检查", "failed", f"分支从 {want or 'detached HEAD'} 变为 {now}"))
        errors.append("分支被切换")
    else:
        checks.append(_check("分支检查", "passed", f"仍在 {now}"))
    if state["conflicts"]:
        shown = "、".join(state["conflicts"][:5])
        checks.append(_check("冲突检查", "failed", f"存在未解决冲突：{shown}"))
        errors.append("存在未解决冲突")
    else:
        checks.append(_check("冲突检查", "passed", "无未解决冲突"))
    checks.append(_check("文件差异", "passed", f"{len(state['files'])} 个文件有改动"))
    return checks, "；".join(errors)


def _run_commands(commands, *, log_path: Path, task_dir: Path, meta: dict, start, wait, deadline, cancelled):
    """依次运行命令。返回 (结果, 失败序号, 退出码)；结果为 passed/failed/timeout/cancelled/io。"""
    try:
        log = log_path.open("ab")
    except OSError:
        return "io", 1, None
    with log:
        for index, cmd in enumerate(commands, 1):
            try:
                if cancelled() or time.time() >= deadline:
                    code, expired = None, True
                else:
                    if meta.get("sandboxed"):
                        from .. import sandbox
                        cmd = sandbox.wrap(cmd, task_dir / "sandbox.sb")
                    proc = start(cmd, cwd=meta["cwd"], stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT)
                    code, expired = wait(proc, deadline)
            except OSError as exc:
                try:
                    log.write(str(exc).encode())
                except OSError:
                    pass
                code, expired = -1, False
            if cancelled():
                return "cancelled", index, code
            if expired:
                return "timeout", index, code
            if code:
                return "failed", index, code
    return "passed", 0, 0


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - 4000))
            return log.read().decode(errors="replace")
    except OSError:
        return ""


LABELS = {"cancelled": "已取消", "timeout": "超时", "io": "日志无法写入"}


def crashed(result: dict, exc: Exception) -> None:
    """集成阶段意外出错时的结构化失败；只记异常类型，不写可能含秘密的异常文本。"""
    info = result.get("integration") if isinstance(result.get("integration"), dict) else {}
    checks = info.get("checks") if isinstance(info.get("checks"), list) else []
    checks.append(_check("集成阶段", "failed", f"内部错误（{type(exc).__name__}）"))
    result["integration"] = {"status": "failed", "branch": info.get("branch", ""), "files": info.get("files", []),
                             "checks": checks, "error": "集成阶段出错"}
    if result.get("status") == "succeeded":
        result.update(status="failed", error=f"集成阶段出错（{type(exc).__name__}）")


def stage(task_dir: Path, meta: dict, result: dict, *, start, wait, deadline, cancelled) -> None:
    """就地更新 result：写入 integration，必要时写 validation 并把状态改为失败。"""
    integration = {"status": "skipped", "branch": "", "files": [], "checks": [], "error": ""}
    result["integration"] = integration
    checks = integration["checks"]
    cwd = Path(meta["cwd"])

    child_issues = [k for k in ("pending_children", "failed_children", "unintegrated_children") if result.get(k)]
    if child_issues:
        checks.append(_check("子任务整合", "failed", "存在未停止、未成功或未整合的必需子任务"))
    else:
        checks.append(_check("子任务整合", "passed", "必需子任务均已成功并整合"))

    def skip_rest(reason: str) -> None:
        for name in ("仓库状态", "构建", "全量测试", "验收后复查"):
            checks.append(_check(name, "skipped", reason))

    def finish() -> None:
        # 没有失败但也没跑全量测试时整体记 skipped，不把"没测"当成通过；单项仍显示实际结果
        states = {c["status"] for c in checks}
        tested = any(c["name"] == "全量测试" and c["status"] == "passed" for c in checks)
        integration["status"] = "failed" if "failed" in states or integration["error"] else (
            "passed" if tested else "skipped")

    if result["status"] != "succeeded" or result.get("review_skipped"):
        reason = result.get("review_skipped") or "主控未成功收尾"
        skip_rest(reason)
        if child_issues:
            integration["error"] = "子任务未全部整合"
        else:
            checks[0] = _check("子任务整合", "skipped", reason)
        finish()
        return

    try:
        (task_dir / "validating").touch()
    except OSError:
        pass  # 只是状态提示文件

    def fail(message: str, status: str = "failed") -> None:
        integration["error"] = message
        result.update(status=status, error=message)

    # 1. 仓库状态（只读）
    try:
        before = repo_state(cwd, meta)
    except (OSError, ValueError, subprocess.SubprocessError, KeyError):
        before = False
    if before is False:
        checks.append(_check("仓库状态", "failed", "读取 Git 状态失败"))
        fail("集成未通过：读取 Git 状态失败")
    elif before is None:
        checks.append(_check("仓库状态", "skipped", "不是 Git 仓库"))
    else:
        integration["branch"], integration["files"] = before["branch"], before["files"]
        repo, err = _repo_checks(before, meta)
        checks.extend(repo)
        if err:
            fail("集成未通过：" + err)

    # 2. 构建，3. 全量测试
    build, tests = meta.get("build") or [], meta.get("tests") or []
    common = dict(task_dir=task_dir, meta=meta, start=start, wait=wait, deadline=deadline, cancelled=cancelled)
    if integration["error"]:
        checks.append(_check("构建", "skipped", "仓库检查未通过"))
        checks.append(_check("全量测试", "skipped", "仓库检查未通过"))
    else:
        build_ok = True
        if not build:
            checks.append(_check("构建", "skipped", "未配置构建命令"))
        else:
            outcome, index, code = _run_commands(build, log_path=task_dir / "build.log", **common)
            build_ok = outcome == "passed"
            if build_ok:
                checks.append(_check("构建", "passed", f"{len(build)} 条构建命令通过"))
            else:
                label = LABELS.get(outcome, f"退出码 {code}")
                checks.append(_check("构建", "failed", f"第 {index} 条构建命令未通过（{label}），见 build.log"))
                fail(f"构建未通过 ({label})，见 build.log", outcome if outcome in ("cancelled", "timeout") else "failed")
            # 构建输出只留在本地 build.log，不写入结果，避免泄露秘密
        if not tests:
            checks.append(_check("全量测试", "skipped", "未配置测试命令"))
        elif not build_ok:
            # 测试没有执行，不写 validation，避免伪造测试结果
            checks.append(_check("全量测试", "skipped", "构建未通过"))
        else:
            result["validation"] = "passed"
            outcome, index, code = _run_commands(tests, log_path=task_dir / "validation.log", **common)
            if outcome != "passed":
                label = LABELS.get(outcome, f"退出码 {code}")
                checks.append(_check("全量测试", "failed", f"第 {index} 条测试命令未通过（{label}），见 validation.log"))
                integration["error"] = "全量测试未通过"
                # 保持原 validation 语义和错误文案
                result.update(status=outcome if outcome in ("cancelled", "timeout") else "failed", validation="failed",
                              error=f"验收未通过 ({code}): {tests[index - 1][0]}，见 validation.log")
            else:
                checks.append(_check("全量测试", "passed", f"{len(tests)} 条测试命令通过"))
            result["validation_tail"] = _tail(task_dir / "validation.log")

    # 4. 验收后复查：构建和测试不能改变分支、引入冲突或改动文件
    ran = any(c["name"] in ("构建", "全量测试") and c["status"] != "skipped" for c in checks)
    if before in (None, False) or not ran:
        checks.append(_check("验收后复查", "skipped", "未运行构建或测试" if before else "无可复查的 Git 状态"))
    else:
        try:
            after = repo_state(cwd, meta)
        except (OSError, ValueError, subprocess.SubprocessError, KeyError):
            after = False
        problems = []
        if not after:
            problems.append("无法读取 Git 状态")
        else:
            if after["branch"] != before["branch"]:
                problems.append("分支被切换")
            if after["conflicts"]:
                problems.append("出现未解决冲突")
            if after["files"] != before["files"] or after["digest"] != before["digest"]:
                problems.append("文件差异发生变化")
                integration["files"] = after["files"]
        if problems:
            checks.append(_check("验收后复查", "failed", "、".join(problems)))
            if result["status"] == "succeeded":
                fail("验收后复查未通过：" + "、".join(problems))
            else:
                integration["error"] = integration["error"] or "验收后复查未通过"
        else:
            checks.append(_check("验收后复查", "passed", "构建和测试后仓库状态未变"))
    if cancelled() and result["status"] != "cancelled":
        # 取消可能落在命令之间或没有命令可跑时，同样不能送审
        integration["error"] = integration["error"] or "已取消"
        result.update(status="cancelled", error=result.get("error") or "已取消")
    finish()
