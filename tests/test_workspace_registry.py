"""Plan3 B2–B4：千机管理工作区的创建、登记、盘点、归档、删除与恢复（只用临时 Git 仓库）。"""
import json
import subprocess
from types import SimpleNamespace

import pytest

from agent_hub.workspace import managed, registry


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def env(tmp_path):
    root = (tmp_path / "agentpilot").resolve()
    for k in managed.KINDS:
        (root / k).mkdir(parents=True)
    src = tmp_path / "source"
    src.mkdir()
    git(src, "init", "-q")
    git(src, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
    home = tmp_path / "home"
    home.mkdir()
    return SimpleNamespace(home=home, agentpilot_root=root), src


def test_create_requires_root_and_valid_kind(env, tmp_path):
    s, src = env
    with pytest.raises(registry.WorkspaceError, match="尚未配置"):
        registry.create(SimpleNamespace(home=s.home, agentpilot_root=None), "review")
    with pytest.raises(registry.WorkspaceError, match="只能在"):
        registry.create(s, "archive")
    with pytest.raises(registry.WorkspaceError, match="不是 Git"):
        registry.create(s, "review", source=str(tmp_path), method="clone")


def test_clone_is_unique_and_registered(env):
    s, src = env
    a = registry.create(s, "review", source=str(src), method="clone", purpose="审查", main_id="m1")
    b = registry.create(s, "review", source=str(src), method="clone")
    assert a["path"] != b["path"] and a["path"].startswith(str(s.agentpilot_root / "review"))
    assert a["commit"] and json.loads((s.home / "workspaces.json").read_text())["items"][a["id"]]["main_id"] == "m1"


def test_assess_blocks_unsafe_reclaim(env):
    s, src = env
    e = registry.create(s, "development", source=str(src), method="clone")
    r = registry.assess(s, e)
    assert r["reclaimable"], r["reasons"]  # 刚克隆、提交都在 origin 上
    git(e["path"], "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "local")
    assert any("本地独有提交" in x for x in registry.assess(s, e)["reasons"])
    git(e["path"], "reset", "-q", "--hard", "HEAD~1")
    (registry.Path(e["path"]) / "new.txt").write_text("x")
    assert any("未提交" in x for x in registry.assess(s, e)["reasons"])
    registry.keep(s, e["id"])
    assert any("保留" in x for x in registry.assess(s, registry.get(s, e["id"]))["reasons"])


def test_archive_verify_remove_restore(env):
    s, src = env
    e = registry.create(s, "review", source=str(src), method="clone")
    path = registry.Path(e["path"])
    (path / "notes.txt").write_text("untracked")  # 未跟踪文件也要保留
    preview = registry.inspect(path)
    (path / "late.txt").write_text("changed")
    with pytest.raises(registry.WorkspaceError, match="状态在预览后发生变化"):
        registry.archive(s, e["id"], confirm_state=preview)
    done = registry.archive(s, e["id"], confirm_state=registry.inspect(path))
    assert done["state"] == "archived" and path.exists()  # 归档不删除原目录
    with pytest.raises(registry.WorkspaceError, match="单独确认"):
        registry.remove_original(s, e["id"])
    (path / "after.txt").write_text("x")
    with pytest.raises(registry.WorkspaceError, match="发生变化"):
        registry.remove_original(s, e["id"], confirmed=True)
    (path / "after.txt").unlink()
    registry.remove_original(s, e["id"], confirmed=True)
    assert not path.exists()
    back = registry.restore(s, e["id"])
    assert back["state"] == "active" and (path / "notes.txt").read_text() == "untracked"
    assert git(path, "rev-parse", "HEAD").strip() == e["commit"]
    with pytest.raises(registry.WorkspaceError, match="只有已归档"):
        registry.restore(s, e["id"])  # 使用中的工作区不能再恢复（避免原目录脱离登记）


def test_tampered_archive_fails_verification(env):
    s, src = env
    e = registry.create(s, "temp")
    (registry.Path(e["path"]) / "a.txt").write_text("a")
    done = registry.archive(s, e["id"])
    record = json.loads(registry.Path(done["archive"]).read_text())
    record["entries"]["a.txt"]["sha256"] = "0" * 64
    registry.Path(done["archive"]).write_text(json.dumps(record))
    with pytest.raises(registry.WorkspaceError, match="不一致"):
        registry.verify(registry.Path(done["archive"]))
    with pytest.raises(registry.WorkspaceError):
        registry.remove_original(s, e["id"], confirmed=True)
    assert registry.Path(e["path"]).exists()


def test_linked_worktree_not_archived(env):
    s, src = env
    e = registry.create(s, "development", source=str(src), method="clone")
    git(e["path"], "worktree", "add", "-q", str(s.agentpilot_root / "temp" / "wt"))
    with pytest.raises(registry.WorkspaceError, match="工作树"):
        registry.archive(s, e["id"])


def test_remove_checks_keep_and_running_tasks(env):
    """B 审查 major：删除原目录前复查保留标记和运行中任务（含未登记关联、但工作目录在其中的任务）。"""
    import os
    s, src = env
    e = registry.create(s, "temp")
    (registry.Path(e["path"]) / "a.txt").write_text("a")
    registry.archive(s, e["id"])
    registry.keep(s, e["id"])
    with pytest.raises(registry.WorkspaceError, match="保留"):
        registry.remove_original(s, e["id"], confirmed=True)
    registry.keep(s, e["id"], False)
    task = s.home / "tasks" / "20261225-120000-dsh-abcdef"
    task.mkdir(parents=True)
    (task / "meta.json").write_text(json.dumps({"worker": "dsh", "cwd": e["path"], "prompt": "p", "created_at": 1}))
    (task / "runner.pid").write_text(str(os.getpid()))
    with pytest.raises(registry.WorkspaceError, match="正在该目录中运行"):
        registry.remove_original(s, e["id"], confirmed=True)
    assert registry.Path(e["path"]).exists()


def test_non_git_dir_with_files_not_reclaimable_and_failed_archive_cleans_up(env, monkeypatch):
    s, src = env
    e = registry.create(s, "temp")
    (registry.Path(e["path"]) / "out.txt").write_text("x")
    assert any("不是 Git" in r for r in registry.assess(s, e)["reasons"])
    monkeypatch.setattr(registry, "verify", lambda p: (_ for _ in ()).throw(registry.WorkspaceError("模拟校验失败")))
    with pytest.raises(registry.WorkspaceError, match="模拟"):
        registry.archive(s, e["id"])
    assert list((s.agentpilot_root / "archive").iterdir()) == []  # 失败时不残留归档文件，可以重试
