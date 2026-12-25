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


def _check(repo, child: bytes, main: bytes | None, name="sales.py"):
    root, tree, folder = repo
    (tree / name).write_bytes(child)
    if main is not None:
        (root / name).write_bytes(main)
    try:
        workspace.verify_integration(root, folder, tree)
        return True
    except ValueError as exc:
        assert name in str(exc) and "尚未整合到主工作区" in str(exc)
        return False


BIG = b"a = 1\n" * 200_000  # 约 1.2 MiB，超过放宽上限


@pytest.mark.parametrize("child, main, ok", [
    (b"x = 1\n", b"x = 1\n", True),
    (b"x = 1\n", b"x = 1", True),            # 主仓库去掉单个末尾换行
    (b"x = 1", b"x = 1\n", True),            # 主仓库补上单个末尾换行
    (b"x = 1\r\n", b"x = 1", True),          # 单个 CRLF 末尾换行
    (b"x = 1\n\n", b"x = 1", False),          # KB-033：缺少多个末尾换行
    (b"x = 1\n\n\n", b"x = 1", False),
    (b"x = 1\n", b"x = 1\n\n", False),        # 较短一边已以换行结尾，不再放宽
    (b"x = 1\r\n", b"x = 1\n", False),        # 换行风格不同
    (b"x = 2\n", b"x = 1", False),
    (b"x = 1 \n", b"x = 1\n", False),
    (b" x = 1\n", b"x = 1\n", False),
    (b"\x89PNG\x00\x01\n", b"\x89PNG\x00\x01", False),   # KB-033：二进制缺少末尾 0x0A
    (b"\xff\xfeabc\n", b"\xff\xfeabc", False),            # 非 UTF-8，无法确定为文本
    (BIG, BIG[:-1], False),                                # 大文件严格比对
    (b"x = 1\n", None, False),                             # 主仓库没有该文件
], ids=["same", "main-drops-lf", "main-adds-lf", "crlf", "two-lf", "three-lf", "extra-after-lf", "crlf-vs-lf",
        "value", "trailing-space", "leading-space", "binary", "non-utf8", "large", "missing"])
def test_trailing_newline_tolerance_in_real_worktree(repo, child, main, ok):
    """KB-030/KB-033：真实 Git 工作树中，只有普通文本恰好差单个末尾换行才算已整合。"""
    assert _check(repo, child, main) is ok


def test_exec_bit_and_symlink_stay_strict(repo):
    root, tree, folder = repo
    (tree / "run.sh").write_text("echo hi\n")
    (tree / "run.sh").chmod(0o755)
    (root / "run.sh").write_text("echo hi")
    with pytest.raises(ValueError, match="run.sh 尚未整合"):
        workspace.verify_integration(root, folder, tree)
    (root / "run.sh").write_text("echo hi\n")  # 内容相同但缺执行位
    with pytest.raises(ValueError, match="run.sh 尚未整合"):
        workspace.verify_integration(root, folder, tree)
    (root / "run.sh").chmod(0o755)
    (tree / "link.txt").symlink_to("base.py")
    (root / "link.txt").write_text("x = 1")
    with pytest.raises(ValueError, match="link.txt 尚未整合"):
        workspace.verify_integration(root, folder, tree)


def test_no_full_read_when_sizes_rule_out_tolerance(repo, monkeypatch):
    """大小差不是 1 或 2 字节、或超过 1 MiB 时不读入文件内容。"""
    reads = []
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self.name) or original(self))
    assert _check(repo, b"x = 1\n\n\n\n", b"x = 1") is False
    assert _check(repo, BIG, BIG[:-1], name="big.py") is False
    assert reads == []
    root, tree, _ = repo
    for name in ("sales.py", "big.py"):  # 前两个文件按原样整合，只留下要核对的 ok.py
        (root / name).write_bytes((tree / name).read_bytes())
    reads.clear()
    assert _check(repo, b"x = 1\n", b"x = 1", name="ok.py") is True and sorted(reads) == ["ok.py", "ok.py"]


@pytest.mark.parametrize("name,data,ok", [
    ("pixel.pgm", b"P5\n2 1\n255\nA\n", False),  # 第二个像素的灰度值为 10
    ("data.bin", b"abc\n", False),
    ("unknown", b"abc\n", False),
    ("data.txt", b"\x01abc\n", False),
    ("notes.md", "订单\n".encode(), True),
])
def test_eof_requires_known_text(repo, name, data, ok):
    assert _check(repo, data, data[:-1], name) is ok
    assert _check(repo, data, data, name)


def test_all_unintegrated_files_listed_at_once(repo):
    """Plan3：一次列出全部未整合文件（真实验收中第一个文件掩盖了后面的说明文件）。"""
    root, tree, folder = repo
    (tree / "max_sale.py").write_text("x = 1\n")
    (root / "max_sale.py").write_text("x = 2\n")
    (tree / "max_sale_notes.md").write_text("notes\n")
    with pytest.raises(ValueError) as err:
        workspace.verify_integration(root, folder, tree)
    assert "max_sale.py" in str(err.value) and "max_sale_notes.md" in str(err.value)
