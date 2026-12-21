import subprocess

from agent_hub import runner, snapshot


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def _repo(path):
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@t")
    _git(path, "config", "user.name", "t")
    (path / "a.txt").write_text("1")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "init")
    return path


def _meta(repo, task_id="t1"):
    return {"id": task_id, "cwd": str(repo), "snapshot": snapshot.take(repo, task_id)}


def test_final_snapshot_saved_for_original_repo(tmp_path):
    repo = _repo(tmp_path / "repo")
    meta = _meta(repo)
    (repo / "a.txt").write_text("2")
    result = {"status": "succeeded"}
    runner._final_snapshot(meta, result)
    final = result["final_snapshot"]
    assert final["ref"] == snapshot.REF_PREFIX + "t1-final"
    assert _git(repo, "show", f"{final['commit']}:a.txt") == "2"
    assert result["status"] == "succeeded" and "final_snapshot_error" not in result
    assert (repo / "a.txt").read_text() == "2" and _git(repo, "status", "--porcelain").strip() == "M a.txt"


def test_invalid_or_missing_snapshot_is_skipped(tmp_path):
    repo = _repo(tmp_path / "repo")
    for snap in (None, {}, {"root": str(repo)}, "x"):
        result = {"status": "succeeded"}
        runner._final_snapshot({"id": "t1", "cwd": str(repo), "snapshot": snap}, result)
        assert result == {"status": "succeeded"}
    assert "t1-final" not in _git(repo, "for-each-ref")


def test_worktree_path_is_rejected(tmp_path):
    repo = _repo(tmp_path / "repo")
    meta = _meta(repo)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", str(wt), "-b", "agent/x")
    meta["cwd"] = str(wt)
    result = {"status": "succeeded"}
    runner._final_snapshot(meta, result)
    assert "final_snapshot" not in result and "原始仓库" in result["final_snapshot_error"]
    assert result["status"] == "succeeded"
    assert "t1-final" not in _git(repo, "for-each-ref")


def test_other_repo_or_missing_dir_does_not_fail_task(tmp_path):
    repo = _repo(tmp_path / "repo")
    other = _repo(tmp_path / "other")
    meta = _meta(repo)
    for cwd in (other, tmp_path / "gone"):
        meta["cwd"] = str(cwd)
        result = {"status": "succeeded"}
        runner._final_snapshot(meta, result)
        assert result["status"] == "succeeded" and "final_snapshot" not in result
        assert result["final_snapshot_error"].startswith("收尾快照未保存")
    assert "t1-final" not in _git(other, "for-each-ref")


def test_take_error_is_reported(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    meta = _meta(repo)
    monkeypatch.setattr(snapshot, "take", lambda *a: (_ for _ in ()).throw(subprocess.SubprocessError("boom")))
    result = {"status": "succeeded"}
    runner._final_snapshot(meta, result)
    assert result["status"] == "succeeded" and "boom" in result["final_snapshot_error"]
