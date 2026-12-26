"""Plan3 D1：归档完整性。归档后任何未经批准的重要变化都必须阻断删除原目录；无变化时正常归档、删除、恢复。
全部在临时目录中执行。"""
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from agent_hub.workspace import managed, registry


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ws(tmp_path):
    root = (tmp_path / "agentpilot").resolve()
    for k in managed.KINDS:
        (root / k).mkdir(parents=True)
    s = SimpleNamespace(home=tmp_path / "home", agentpilot_root=root)
    s.home.mkdir()
    e = registry.create(s, "temp")
    p = registry.Path(e["path"])
    (p / "a.txt").write_text("aaaa")
    (p / "run.sh").write_text("echo hi\n")
    (p / "sub").mkdir()
    (p / "sub" / "b.txt").write_text("b")
    (p / "empty").mkdir()
    (p / ".hidden").write_text("h")
    os.symlink("a.txt", p / "link")
    os.symlink("nowhere", p / "dangling")
    os.symlink("sub", p / "dirlink")
    registry.archive(s, e["id"])
    return s, e, p


CHANGES = {
    "content": lambda p: (p / "a.txt").write_text("aaab"),  # 同大小内容变化
    "add_file": lambda p: (p / "new.txt").write_text("n"),
    "delete_file": lambda p: (p / "sub" / "b.txt").unlink(),
    "rename_file": lambda p: (p / "a.txt").rename(p / "a2.txt"),
    "add_empty_dir": lambda p: (p / "newdir").mkdir(),
    "delete_empty_dir": lambda p: (p / "empty").rmdir(),
    "new_dir_symlink": lambda p: os.symlink("sub", p / "dirlink2"),
    "symlink_target": lambda p: (os.unlink(p / "link"), os.symlink("run.sh", p / "link")),
    "dangling_target": lambda p: (os.unlink(p / "dangling"), os.symlink("elsewhere", p / "dangling")),
    "file_to_dir": lambda p: ((p / "a.txt").unlink(), (p / "a.txt").mkdir()),
    "file_to_symlink": lambda p: ((p / "run.sh").unlink(), os.symlink("a.txt", p / "run.sh")),
    "exec_bit": lambda p: (p / "run.sh").chmod(0o755),
    "hidden": lambda p: (p / ".hidden").write_text("x"),
}


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_change_after_archive_blocks_removal(ws, change):
    s, e, p = ws
    CHANGES[change](p)
    with pytest.raises(registry.WorkspaceError):
        registry.remove_original(s, e["id"], confirmed=True)
    assert p.exists()


def test_unchanged_archive_removes_and_restores_exactly(ws):
    s, e, p = ws
    registry.remove_original(s, e["id"], confirmed=True)
    assert not p.exists()
    registry.restore(s, e["id"])
    assert os.readlink(p / "link") == "a.txt" and os.readlink(p / "dangling") == "nowhere" and os.readlink(p / "dirlink") == "sub"
    assert (p / "empty").is_dir() and (p / ".hidden").read_text() == "h" and (p / "sub" / "b.txt").read_text() == "b"


def test_corrupted_or_missing_manifest_blocks(ws):
    s, e, p = ws
    manifest = registry.Path(registry.get(s, e["id"])["archive"])
    tar = registry.Path(json.loads(manifest.read_text())["tar"])
    with open(tar, "r+b") as f:
        f.seek(20)
        f.write(b"XXXX")
    with pytest.raises(registry.WorkspaceError):
        registry.remove_original(s, e["id"], confirmed=True)
    manifest.write_text("{broken")
    with pytest.raises((registry.WorkspaceError, ValueError)):
        registry.remove_original(s, e["id"], confirmed=True)
    assert p.exists()


def test_git_repo_with_untracked_roundtrip(tmp_path):
    root = (tmp_path / "agentpilot").resolve()
    for k in managed.KINDS:
        (root / k).mkdir(parents=True)
    src = tmp_path / "src"
    src.mkdir()
    git(src, "init", "-q")
    git(src, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "i")
    s = SimpleNamespace(home=tmp_path / "home", agentpilot_root=root)
    s.home.mkdir()
    e = registry.create(s, "review", source=str(src), method="clone")
    p = registry.Path(e["path"])
    (p / "untracked.txt").write_text("u")
    registry.archive(s, e["id"])
    registry.remove_original(s, e["id"], confirmed=True)
    registry.restore(s, e["id"])
    assert (p / "untracked.txt").read_text() == "u" and git(p, "rev-parse", "HEAD").strip() == e["commit"]
    assert "untracked.txt" in git(p, "status", "--porcelain")


def test_large_file_streamed(ws, monkeypatch):
    s, e, p = ws
    big = registry.create(s, "temp")
    bp = registry.Path(big["path"])
    with open(bp / "big.bin", "wb") as f:
        f.write(os.urandom(1 << 20) * 8)
    reads = []
    real_open = open
    monkeypatch.setattr("builtins.open", lambda *a, **k: (reads.append(a[0]) or real_open(*a, **k)))
    monkeypatch.setattr(registry.Path, "read_bytes", lambda self: pytest.fail("不能整体读入"))
    registry.archive(s, big["id"])
    assert reads


def test_preview_state_compared_on_dirty_unpushed_and_content(ws):
    s, e, p = ws
    e2 = registry.create(s, "temp")
    p2 = registry.Path(e2["path"])
    (p2 / "f.txt").write_text("1111")
    preview = registry.preview(s, e2["id"])
    (p2 / "f.txt").write_text("2222")  # 同大小修改
    with pytest.raises(registry.WorkspaceError, match="变化"):
        registry.archive(s, e2["id"], confirm_state=preview)


def test_legacy_v1_archive_restorable_but_not_removable(ws):
    """旧版清单：能校验和恢复，但不能据此删除原目录；不改写历史清单文件。"""
    s, e, p = ws
    manifest = registry.Path(registry.get(s, e["id"])["archive"])
    record = json.loads(manifest.read_text())
    legacy = {k: v for k, v in record.items() if k not in ("manifest_version", "entries", "git_evidence", "source_inode")}
    legacy["files"] = registry._legacy_manifest(p)
    manifest.write_text(json.dumps(legacy))
    before = manifest.read_bytes()
    registry.verify(manifest)
    with pytest.raises(registry.WorkspaceError, match="旧版归档"):
        registry.remove_original(s, e["id"], confirmed=True)
    assert manifest.read_bytes() == before and p.exists()


def test_source_changed_during_archive_is_rejected(ws, monkeypatch):
    s, e, p = ws
    e2 = registry.create(s, "temp")
    p2 = registry.Path(e2["path"])
    (p2 / "f").write_text("1")
    real = registry.tarfile.open

    def racing(*a, **k):
        (p2 / "late").write_text("x")  # 打包时有进程写入
        return real(*a, **k)
    monkeypatch.setattr(registry.tarfile, "open", racing)
    with pytest.raises(registry.WorkspaceError, match="归档过程中"):
        registry.archive(s, e2["id"])
    assert list((s.agentpilot_root / "archive").glob(p2.name + "*")) == []


def test_replaced_directory_rejected(ws):
    import shutil
    s, e, p = ws
    tmp = p.with_name(p.name + "-copy")
    shutil.copytree(p, tmp, symlinks=True)
    shutil.rmtree(p)
    tmp.rename(p)  # 内容相同但已不是原来登记的目录
    with pytest.raises(registry.WorkspaceError, match="替换"):
        registry.remove_original(s, e["id"], confirmed=True)
