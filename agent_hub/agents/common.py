"""各适配器共用的提示尾注与 Git 元数据目录查找（从 workers.py 迁入，workers 保留同名导出）。"""
from __future__ import annotations

import subprocess
from pathlib import Path

REPORT_FOOTER = """

---
完成后请按以下格式汇报（这段汇报会被主控 agent 读取）：
1. 结论：完成 / 部分完成 / 失败
2. 改动的文件列表
3. 执行过的验证命令及结果
4. 遗留问题或需要主控决定的事项
"""


def git_dirs_outside(cwd: Path | None) -> list[str]:
    """cwd 所在 git 仓库的元数据目录里，不在 cwd 之内的那些（物理绝对路径）。

    git worktree 的元数据在主仓库的 .git/worktrees/<名> 和 .git 下；cwd 是仓库子目录时 .git 也在 cwd 外。
    worker 的沙箱只放行 cwd，不加这些目录就没法 git add / commit（写 index、objects、refs 被拒绝）。
    """
    if cwd is None:
        return []
    try:
        out = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    base = Path(cwd).resolve()
    dirs = []
    for line in out.stdout.splitlines():
        p = Path(line.strip()).resolve()
        if line.strip() and not (p == base or p.is_relative_to(base)) and str(p) not in dirs:
            dirs.append(str(p))
    # git-dir（worktrees/<名>）在 common-dir 之内时只需要 common-dir
    return [d for d in dirs if not any(d != o and Path(d).is_relative_to(o) for o in dirs)]


def git_add_dirs(cwd: Path | None, settings) -> list[str]:
    """同 git_dirs_outside，但去掉受保护目录（agent-hub 自身、.kiro）里的 .git，避免借 worktree 绕过保护。"""
    from ..config import protected_dirs
    prot = protected_dirs(settings)
    return [d for d in git_dirs_outside(cwd)
            if not any(Path(d) == p or Path(d).is_relative_to(p) for p in prot)]
