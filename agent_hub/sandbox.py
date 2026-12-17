"""macOS 系统沙箱（sandbox-exec）：在系统层面限制 Kiro 及它拉起的所有子进程能写的位置。

Kiro 自己的权限规则只拦工具调用：shell 的输出重定向（echo x > 文件）、python 写文件都拦不住。
sandbox-exec 由内核执行，子进程（MCP server、dsh、WorkBuddy）继承同样的限制。

策略：默认允许，禁止所有写入，再放行：
- 可写目录（目标项目目录或全部允许的工作目录，由配置决定）
- 目标目录所在仓库的 git 元数据目录（worktree 的 .git 在目标目录外）
- 各 CLI 自己的状态和缓存目录（~/.kiro、~/.agent-hub、~/.dsh、uv 缓存等）和临时目录
受保护目录、只读参考目录在最后再次禁止，优先级高于前面的放行。

sandbox-exec 被 Apple 标为弃用，但目前仍可用；不可用时返回 None，调用方按原方式运行。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def available() -> bool:
    return Path(SANDBOX_EXEC).exists()


def _q(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _variants(p: Path) -> list[str]:
    """路径的几种写法：/tmp 和 /var 在 macOS 上是 /private 下的链接，规则里两种都写。"""
    s = {str(p), str(p.resolve())}
    for x in list(s):
        if x.startswith("/private/"):
            s.add(x[len("/private"):])
    return sorted(s)


def state_dirs() -> list[Path]:
    """各 CLI 运行时必须能写的目录（状态、会话、日志、缓存）。"""
    home = Path.home()
    dirs = [home / ".kiro", home / "Library/Application Support/kiro-cli", home / ".agent-hub",
            home / ".cache", home / ".local/share/uv", home / ".dsh", home / ".codebuddy", home / ".workbuddy",
            home / ".claude", home / ".codex", home / ".npm", home / "Library/Caches", home / ".config/agent-hub",
            Path("/private/tmp"), Path("/private/var/folders")]
    for name in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR"):
        try:
            v = subprocess.run(["getconf", name], capture_output=True, text=True, timeout=5).stdout.strip()
            if v:
                dirs.append(Path(v))
        except (OSError, subprocess.SubprocessError):
            pass
    return dirs


def build_profile(writable: list[Path], denied: list[Path]) -> str:
    home = str(Path.home())
    allow = [d for p in [*writable, *state_dirs()] for d in _variants(p)]
    deny = [d for p in denied for d in _variants(p)]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        "(allow file-write*",
        *[f"  (subpath {_q(d)})" for d in dict.fromkeys(allow)],
        f"  (regex #\"^{home}/\\.claude\\.json\")",   # Claude Code 的配置文件及其临时文件
        '  (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper")',
        '  (regex #"^/dev/fd/") (regex #"^/dev/ttys"))',
    ]
    if deny:  # 放在最后：后面的规则优先
        lines += ["(deny file-write*", *[f"  (subpath {_q(d)})" for d in dict.fromkeys(deny)], ")"]
    return "\n".join(lines) + "\n"


def wrap(argv: list[str], profile_path: Path) -> list[str]:
    return [SANDBOX_EXEC, "-f", str(profile_path), *argv]
