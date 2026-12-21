import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_hub import checkpoints, hub, main_detail, snapshot

LEAD = "20261221-100000-kiro-aaaaaa"
OTHER = "20261221-110000-kiro-bbbbbb"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


def record(home, tid, meta, result=None):
    d = home / "tasks" / tid
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"worker": "kiro", "role": "lead", "prompt": "需求 " + tid,
                                             "created_at": 1, **meta}))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", "finished_at": 2, **(result or {})}))


def tree_state(path):
    return {str(p): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
            for p in Path(path).rglob("*")}


@pytest.fixture
def env(tmp_path):
    tmp_path = tmp_path.resolve()
    projects, home = tmp_path / "projects", tmp_path / "home"
    repo = projects / "repo"
    app = repo / "app"
    (app / "src").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (app / "src" / "a.py").write_text("v1\n")
    (app / "run.sh").write_text("#!/bin/sh\n")
    (app / "run.sh").chmod(0o755)
    (repo / "outside.txt").write_text("不在项目子树\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    sub = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sub},app/vendor")  # 子模块
    os.symlink("/etc/passwd", app / "link")
    git(repo, "add", "app/link")
    git(repo, "commit", "-qm", "sub+link")
    (app / "src" / "a.py").write_text("dirty\n")
    (app / "untracked.txt").write_text("未跟踪\n")
    snap = snapshot.take(app, LEAD)
    (app / "src" / "a.py").write_text("v2\n")
    final = snapshot.take(app, LEAD + "-final")
    # 恶意配置：任何钩子、过滤器、fsmonitor 被执行都会留下标记
    marker = tmp_path / "pwned"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(0o755)
    git(repo, "config", "filter.evil.smudge", str(script))
    git(repo, "config", "filter.evil.clean", str(script))
    git(repo, "config", "core.fsmonitor", str(script))
    (repo / ".git" / "hooks" / "post-checkout").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (repo / ".git" / "hooks" / "post-checkout").chmod(0o755)
    (app / ".gitattributes").write_text("* filter=evil\n")
    record(home, LEAD, {"cwd": str(app), "snapshot": snap}, {"final_snapshot": final})
    record(home, OTHER, {"cwd": str(app), "created_at": 5})
    s = SimpleNamespace(home=home, allowed_roots=(projects,))
    return SimpleNamespace(s=s, repo=repo, app=app, snap=snap, final=final, marker=marker, home=home)


def test_list_points_and_report(env):
    row = main_detail.find(env.s, LEAD)
    records = checkpoints._records(env.s, row)
    points = checkpoints.list_points(row, records)
    assert points == [
        {"task_id": LEAD, "stage": "派发前", "branch": "main", "commit": env.snap["commit"], "created_at": 1},
        {"task_id": LEAD + "-final", "stage": "送审前", "branch": "main", "commit": env.final["commit"], "created_at": 2}]
    detail = main_detail.build(env.s, LEAD)
    assert detail["checkpoints"] == points
    assert detail["report"]["metrics"]["calls"]["by_role"] == {"lead": 1}


def test_preview_restore_private_copy_without_touching_repo(env):
    before = tree_state(env.repo)
    p = checkpoints.preview(env.s, LEAD, LEAD)
    assert set(p) == {"token", "files", "total", "stage", "branch"}
    assert p["files"] == ["run.sh", "src/a.py", "untracked.txt"] and p["total"] == 3
    assert p["stage"] == "派发前" and p["branch"] == "main"
    out = checkpoints.restore(env.s, LEAD, LEAD, p["token"])
    dest = Path(out["path"])
    assert dest.is_absolute() and dest.parent == (env.home / "recovered").resolve()
    assert (dest / "src" / "a.py").read_text() == "dirty\n"
    assert (dest / "untracked.txt").read_text() == "未跟踪\n"
    assert os.access(dest / "run.sh", os.X_OK)
    assert not (dest / "link").exists() and not (dest / "vendor").exists() and not (dest / "outside.txt").exists()
    assert not env.marker.exists()
    assert tree_state(env.repo) == before
    assert checkpoints.restore(env.s, LEAD, LEAD, p["token"]) == out  # 重复确认幂等
    assert len([d for d in (env.home / "recovered").iterdir() if not d.name.startswith(".")]) == 1
    f = checkpoints.preview(env.s, LEAD, LEAD + "-final")
    assert f["stage"] == "送审前"
    dest2 = Path(checkpoints.restore(env.s, LEAD, LEAD + "-final", f["token"])["path"])
    assert dest2 != dest and (dest2 / "src" / "a.py").read_text() == "v2\n"
    assert not env.marker.exists() and tree_state(env.repo) == before


def test_stale_preview_detects_untracked_changes(env):
    p = checkpoints.preview(env.s, LEAD, LEAD)
    (env.app / "new.txt").write_text("x")
    with pytest.raises(hub.HubError, match="过期"):
        checkpoints.restore(env.s, LEAD, LEAD, p["token"])
    p = checkpoints.preview(env.s, LEAD, LEAD)
    (env.app / "untracked.txt").write_text("changed!")
    with pytest.raises(hub.HubError, match="过期"):
        checkpoints.restore(env.s, LEAD, LEAD, p["token"])
    assert not [d for d in (env.home / "recovered").iterdir() if not d.name.startswith(".")]


def test_ref_must_match_commit(env):
    p = checkpoints.preview(env.s, LEAD, LEAD)
    git(env.repo, "update-ref", snapshot.REF_PREFIX + LEAD, env.final["commit"])
    with pytest.raises(hub.HubError, match="引用"):
        checkpoints.preview(env.s, LEAD, LEAD)
    with pytest.raises(hub.HubError, match="引用"):
        checkpoints.restore(env.s, LEAD, LEAD, p["token"])
    git(env.repo, "update-ref", "-d", snapshot.REF_PREFIX + LEAD)
    with pytest.raises(hub.HubError, match="引用"):
        checkpoints.preview(env.s, LEAD, LEAD)


def test_ownership_roots_and_tokens(env):
    with pytest.raises(hub.HubError, match="不属于"):
        checkpoints.preview(env.s, OTHER, LEAD)
    with pytest.raises(hub.HubError, match="不属于"):
        checkpoints.preview(env.s, OTHER, OTHER)
    with pytest.raises(hub.HubError, match="无效"):
        checkpoints.preview(env.s, LEAD, "../x")
    with pytest.raises(hub.HubError):
        checkpoints.preview(env.s, "20261221-120000-kiro-cccccc", LEAD)
    p = checkpoints.preview(env.s, LEAD, LEAD)
    with pytest.raises(hub.HubError, match="不匹配"):
        checkpoints.restore(env.s, LEAD, LEAD + "-final", p["token"])
    with pytest.raises(hub.HubError, match="无效"):
        checkpoints.restore(env.s, LEAD, LEAD, "../../etc")
    with pytest.raises(hub.HubError, match="不存在"):
        checkpoints.restore(env.s, LEAD, LEAD, "A" * 43)
    narrow = SimpleNamespace(home=env.home, allowed_roots=(env.repo.parent / "elsewhere",))
    with pytest.raises(hub.HubError, match="允许"):
        checkpoints.preview(narrow, LEAD, LEAD)
    with pytest.raises(hub.HubError, match="允许"):
        checkpoints.restore(narrow, LEAD, LEAD, p["token"])


def test_snapshot_root_mismatch_and_expired(env, monkeypatch):
    meta_file = env.home / "tasks" / LEAD / "meta.json"
    meta = json.loads(meta_file.read_text())
    good = dict(meta)
    meta["snapshot"] = {**meta["snapshot"], "root": str(env.app / "src")}
    meta_file.write_text(json.dumps(meta))
    with pytest.raises(hub.HubError, match="不一致"):
        checkpoints.preview(env.s, LEAD, LEAD)
    meta_file.write_text(json.dumps(good))
    p = checkpoints.preview(env.s, LEAD, LEAD)
    monkeypatch.setattr(checkpoints, "PREVIEW_TTL", -1)
    with pytest.raises(hub.HubError, match="过期"):
        checkpoints.restore(env.s, LEAD, LEAD, p["token"])


def test_symlinked_recovered_dir_refused(env, tmp_path):
    env.home.mkdir(exist_ok=True)
    os.symlink(env.app, env.home / "recovered")
    with pytest.raises(hub.HubError, match="符号链接"):
        checkpoints.preview(env.s, LEAD, LEAD)
