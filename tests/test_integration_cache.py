"""KB-025：子工作树中运行测试产生的字节码缓存不阻断整合核对，其他未合入文件仍阻断。"""
from pathlib import Path

import pytest

from agent_hub import workspace

TASK = "20261223-140000-kiro-aaaaaa"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        workspace.git(root, *args)
    (root / "base.py").write_text("x = 1\n")
    workspace.git(root, "add", "-A")
    workspace.git(root, "commit", "-qm", "init")
    tree = workspace.create(root, TASK, True)
    folder = tmp_path / "tasks" / TASK
    folder.mkdir(parents=True)
    return root, tree, folder


def test_bytecode_cache_is_not_a_deliverable(repo):
    root, tree, folder = repo
    (tree / "sales.py").write_text("def metric(rows): return 0\n")
    (root / "sales.py").write_text("def metric(rows): return 0\n")
    for name in ("__pycache__/sales.cpython-312.pyc", ".pytest_cache/v/cache/nodeids", "sub/__pycache__/a.pyc",
                 "legacy.pyc"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_bytes(b"cache")
    workspace.verify_integration(root, folder, tree)


def test_tracked_bytecode_and_cache_symlinks_still_block(repo, tmp_path):
    root, tree, folder = repo
    (tree / "lib.pyc").write_bytes(b"tracked")
    workspace.git(tree, "add", "lib.pyc")  # 被跟踪的 .pyc 是交付物，必须整合
    with pytest.raises(ValueError, match="lib.pyc"):
        workspace.verify_integration(root, folder, tree)
    workspace.git(tree, "rm", "-q", "--cached", "lib.pyc")
    (tree / "lib.pyc").unlink()
    (tree / "__pycache__").mkdir()
    (tree / "__pycache__" / "link.pyo").symlink_to(tmp_path)  # 缓存目录中的符号链接不按缓存跳过
    with pytest.raises(ValueError, match="link.pyo"):
        workspace.verify_integration(root, folder, tree)


@pytest.mark.parametrize("name", ["sales.py", "pycache_notes.txt", "data/__pycache__", "report.pyc.txt"])
def test_other_untracked_files_still_block(repo, name):
    root, tree, folder = repo
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text("deliverable")
    with pytest.raises(ValueError, match="尚未整合到主工作区"):
        workspace.verify_integration(root, folder, tree)


@pytest.mark.parametrize("main_text, ok", [("x = 1", True), ("x = 1\n\n", True), ("x = 1\r\n", True),
                                           ("x = 2\n", False), ("x = 1 \n", False), (" x = 1\n", False)])
def test_trailing_newline_difference_counts_as_integrated(repo, main_text, ok):
    """KB-030：主控改写文件时去掉或增加末尾换行，内容相同即视为已整合；其他差异仍阻断。"""
    root, tree, folder = repo
    (tree / "sales.py").write_text("x = 1\n")
    (root / "sales.py").write_text(main_text)
    if ok:
        workspace.verify_integration(root, folder, tree)
    else:
        with pytest.raises(ValueError, match="sales.py 尚未整合到主工作区"):
            workspace.verify_integration(root, folder, tree)
