"""Hub-managed Git worktrees. Call creation and release under the dispatch lock."""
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


def release(root: Path, task_id: str, path: Path, *, child=True, expected_head=None) -> None:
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
