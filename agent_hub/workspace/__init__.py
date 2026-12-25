"""Hub-managed Git worktrees. Call creation and release under the dispatch lock."""
import hashlib
import re
import subprocess
from pathlib import Path

CHILD_DIR = ".agent-hub-worktrees"


def git(root: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              check=True, timeout=60, stdin=subprocess.DEVNULL).stdout.rstrip("\n")
    except subprocess.CalledProcessError as exc:
        raise ValueError(exc.stderr.strip() or "Git 操作失败") from exc


def current_commit(root: Path) -> str | None:
    """Return None for an unborn branch, but propagate Git execution errors."""
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
                            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    if result.returncode == 1:
        git(root, "symbolic-ref", "HEAD")
        return None
    result.check_returncode()
    return result.stdout.strip()


def root_of(path: Path) -> Path | None:
    return next((p for p in (path, *path.parents) if (p / ".git").exists()), None)


def destination(root: Path, task_id: str, child: bool) -> Path:
    return root / CHILD_DIR / task_id if child else root.parent / f"agent-{task_id}"


def create(root: Path, task_id: str, child: bool) -> Path:
    target = destination(root, task_id, child)
    if target.resolve() != target or target.exists() or target.is_symlink():
        raise ValueError("工作树目录已存在或路径包含符号链接")
    if git(root, "rev-parse", "--show-prefix") or git(root, "status", "--porcelain"):
        raise ValueError("独立工作树需要从干净的仓库根目录启动")
    if child:
        if git(root, "ls-files", "--", CHILD_DIR):
            raise ValueError("项目已跟踪 Hub 工作树目录")
        # A linked worktree has a .git file. Git resolves its shared exclude file.
        exclude = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        rule = f"/{CHILD_DIR}/"
        if not exclude.exists() or rule not in exclude.read_text().splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a") as f:
                f.write(f"\n{rule}\n")
    git(root, "worktree", "add", "-b", f"agent/{task_id}", str(target), "HEAD")
    return target


def release(root: Path, task_id: str, path: Path, *, child=True, expected_head=None) -> str:
    if path != destination(root, task_id, child) or path.resolve() != path or not (path / ".git").is_file():
        raise ValueError("只能清理当前主控创建的子工作树")
    branch = f"agent/{task_id}"
    if git(path, "branch", "--show-current") != branch:
        raise ValueError("工作树分支已变更")
    if git(path, "status", "--porcelain", "--ignored", "--untracked-files=all"):
        raise ValueError("子工作树仍有修改或遗留文件，保留目录")
    head = git(path, "rev-parse", "HEAD")
    if expected_head and head != expected_head:
        raise ValueError("工作树已有新提交，保留目录")
    if git(root, "merge-base", head, "HEAD") != head:
        raise ValueError("子任务提交尚未合入主控，保留工作树")
    git(root, "worktree", "remove", str(path))
    return head


def _file_state(path: Path):
    if path.is_symlink():
        return ("symlink", path.readlink())
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"无法核对特殊文件或子模块 {path.name}")
    with path.open("rb") as stream:
        return ("file", path.stat().st_mode & 0o100, hashlib.file_digest(stream, "sha256").digest())


TEXT_TOLERANCE_LIMIT = 1 << 20  # 超过 1 MiB 的文件不读入内存，一律按摘要严格比对


# 合法 UTF-8 也可能是二进制数据（例如灰度像素）。未知格式始终按字节核对。
_TEXT_SUFFIXES = frozenset({
    ".py", ".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".html", ".sh",
    ".md", ".rst", ".txt", ".toml", ".json", ".yaml", ".yml", ".ini", ".sql",
})


def _integrated(child: Path, main: Path) -> bool:
    """子工作树中的文件是否已整合到主工作区（KB-030、KB-033）。

    默认按类型、执行位和 SHA-256 严格比对。唯一的放宽：已知文本后缀且两边都是 1 MiB 以内的 UTF-8 文本，
    其中一边恰好比另一边在末尾多一个换行（\n 或 \r\n），且较短的一边原本不以换行结尾。
    二进制、无法确定为文本、多个末尾换行、换行风格不同或其他任何差异都算未整合；符号链接、删除和执行位照旧严格判断。
    """
    a, b = _file_state(child), _file_state(main)
    if a == b:
        return True
    if not (a and b and a[0] == b[0] == "file" and a[1] == b[1]):
        return False
    if child.suffix.lower() not in _TEXT_SUFFIXES:
        return False
    sizes = child.stat().st_size, main.stat().st_size
    if abs(sizes[0] - sizes[1]) not in (1, 2) or max(sizes) > TEXT_TOLERANCE_LIMIT:
        return False  # 摘要已流式计算，无需再次读取
    short, long = sorted((child.read_bytes(), main.read_bytes()), key=len)
    if not (_is_text(short) and _is_text(long)) or short.endswith((b"\n", b"\r")):
        return False
    return long in (short + b"\n", short + b"\r\n")


_NON_TEXT = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _is_text(data: bytes) -> bool:
    if _NON_TEXT.search(data):
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


CACHE_DIRS = ("__pycache__", ".pytest_cache")


def _generated_cache(name: str) -> bool:
    """未跟踪的 Python 字节码和 pytest 缓存。只认标准目录名和后缀，其他未跟踪文件仍需整合。"""
    parts = Path(name).parts
    return any(part in CACHE_DIRS for part in parts[:-1]) or name.endswith((".pyc", ".pyo"))


def verify_integration(root: Path, directory: Path, path: Path) -> None:
    """核对已合入的提交及手动复制的文件，不修改索引或删除子工作树。"""
    if path != destination(root, directory.name, True) or path.resolve() != path:
        raise ValueError("子工作树路径不匹配")
    released = not path.exists()
    if released:
        marker = directory / "released_head"
        if not marker.exists():
            raise ValueError("子工作树缺失且无释放记录")
        head = marker.read_text().strip()
    else:
        if not (path / ".git").is_file() or git(path, "branch", "--show-current") != f"agent/{directory.name}":
            raise ValueError("子工作树或分支已变更")
        head = git(path, "rev-parse", "HEAD")
    if git(root, "merge-base", head, "HEAD") != head:
        raise ValueError("子任务提交尚未合入主控")
    if released:
        return
    changes = git(path, "status", "--porcelain=v1", "--no-renames", "--untracked-files=all", "-z")
    pending = []  # Plan3：一次列出全部未整合的文件，避免逐轮只看到第一个
    for entry in changes.split("\0"):
        if not entry:
            continue
        xy, name = entry[:2], entry[3:]
        if xy == "??" and _generated_cache(name) and not (path / name).is_symlink():
            continue  # 运行测试产生的 Python 字节码缓存不是交付物（KB-025）
        if xy != "??" and " " not in xy:
            raise ValueError(f"{name} 有冲突或不同的暂存与工作区版本，请先核对")
        if not _integrated(path / name, root / name):
            pending.append(name)
    if pending:
        raise ValueError(f"{'、'.join(pending[:20])}{' 等' if len(pending) > 20 else ''} 尚未整合到主工作区")
