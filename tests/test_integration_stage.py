"""独立集成阶段：用模拟 CLI 和真实临时 Git 仓库直接驱动 runner。"""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agent_hub import hub, integration, lifecycle, review, runner

PY = sys.executable


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / "old.py").write_text("y = 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return path


@pytest.fixture
def reviews(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("AGENT_HUB_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hub, "start_review", lambda task_id, settings: calls.append(task_id) or {"review_id": "R1"})
    return calls


def make_task(tmp_path, cwd, script, *, build=(), tests=(), timeout=60, git_repo=True, **extra):
    task_dir = tmp_path / "home" / "tasks" / "lead1"
    task_dir.mkdir(parents=True)
    meta = {"id": "lead1", "worker": "mock", "role": "lead", "cwd": str(cwd), "argv": [PY, "-c", script],
            "timeout_s": timeout, "prompt": "x", "tests": [list(c) for c in tests], "build": [list(c) for c in build],
            "git_base": review.baseline(cwd) if git_repo else None,
            "integration_branch": integration.branch_of(cwd), **extra}
    (task_dir / "meta.json").write_text(json.dumps(meta))
    return task_dir


def run(task_dir):
    runner.run(task_dir)
    return json.loads((task_dir / "result.json").read_text())


def checks(result):
    return {c["name"]: c["status"] for c in result["integration"]["checks"]}


WRITE = "import pathlib; pathlib.Path('new.py').write_text('x = 1'); pathlib.Path('old.py').write_text('y = 2')"


def test_build_then_tests_pass_and_review(tmp_path, repo, reviews):
    marker = tmp_path / "order.txt"
    build = [[PY, "-c", f"open({str(marker)!r}, 'a').write('build ')", "--token=SECRET123"]]
    tests = [[PY, "-c", f"open({str(marker)!r}, 'a').write('test')"]]
    result = run(make_task(tmp_path, repo, WRITE, build=build, tests=tests))
    assert result["status"] == "succeeded" and result["validation"] == "passed"
    assert marker.read_text() == "build test"
    info = result["integration"]
    assert info["status"] == "passed" and info["branch"] == "main" and info["error"] == ""
    assert info["files"] == ["new.py", "old.py"]
    assert all(v == "passed" for v in checks(result).values()), info
    assert set(checks(result)) == {"子任务整合", "分支检查", "冲突检查", "文件差异", "构建", "全量测试", "验收后复查"}
    assert "SECRET123" not in json.dumps(info, ensure_ascii=False)
    assert reviews == ["lead1"] and result["review_id"] == "R1"


def test_build_failure_blocks_tests_and_review(tmp_path, repo, reviews):
    ran = tmp_path / "tests_ran"
    task_dir = make_task(tmp_path, repo, WRITE, build=[[PY, "-c", "print('compile error'); exit(4)", "SECRET"]],
                         tests=[[PY, "-c", f"open({str(ran)!r}, 'w')"]])
    result = run(task_dir)
    assert result["status"] == "failed" and "validation" not in result  # 测试没跑，不伪造
    assert not ran.exists() and not reviews and "review_id" not in result
    assert checks(result)["构建"] == "failed" and checks(result)["全量测试"] == "skipped"
    assert "build_tail" not in result and "compile error" in (task_dir / "build.log").read_text()
    assert "SECRET" not in json.dumps(result, ensure_ascii=False) and "compile error" not in json.dumps(result)
    assert (repo / "new.py").exists()  # 保留现场
    assert lifecycle.delivery(task_dir, result, lambda d: {}) == "failed"


def test_branch_switch_fails(tmp_path, repo, reviews):
    script = WRITE + "; import subprocess; subprocess.run(['git', 'switch', '-qc', 'other'], check=True)"
    result = run(make_task(tmp_path, repo, script, tests=[[PY, "-c", "pass"]]))
    assert result["status"] == "failed" and result["integration"]["status"] == "failed"
    assert checks(result)["分支检查"] == "failed" and checks(result)["全量测试"] == "skipped"
    assert result["integration"]["branch"] == "other" and "validation" not in result and not reviews
    assert git(repo, "branch", "--show-current").strip() == "other"  # 不切回


def test_unresolved_conflict_fails(tmp_path, repo, reviews):
    script = """
import subprocess, pathlib
def g(*a): subprocess.run(['git', *a], check=True, capture_output=True)
g('switch', '-qc', 'side'); pathlib.Path('old.py').write_text('side'); g('commit', '-qam', 's')
g('switch', '-q', 'main'); pathlib.Path('old.py').write_text('main'); g('commit', '-qam', 'm')
subprocess.run(['git', 'merge', 'side'], capture_output=True)
"""
    result = run(make_task(tmp_path, repo, script))
    assert result["status"] == "failed" and checks(result)["冲突检查"] == "failed", result["integration"]
    assert "old.py" in result["integration"]["files"] and not reviews


def test_tests_changing_files_fail_recheck(tmp_path, repo, reviews):
    tests = [[PY, "-c", "import pathlib; pathlib.Path('generated.txt').write_text('x')"]]
    result = run(make_task(tmp_path, repo, WRITE, tests=tests))
    assert result["validation"] == "passed" and result["status"] == "failed"
    assert checks(result)["验收后复查"] == "failed" and "generated.txt" in result["integration"]["files"]
    assert not reviews


def test_test_failure_keeps_validation_semantics(tmp_path, repo, reviews):
    result = run(make_task(tmp_path, repo, WRITE, tests=[[PY, "-c", "exit(2)"]]))
    assert result["status"] == "failed" and result["validation"] == "failed"
    assert result["error"].startswith("验收未通过 (2)") and checks(result)["全量测试"] == "failed"
    assert not reviews


def test_non_git_and_no_tests_not_forged(tmp_path, reviews):
    plain = tmp_path / "plain"
    plain.mkdir()
    result = run(make_task(tmp_path, plain, "print('ok')", git_repo=False))
    assert result["status"] == "succeeded" and "validation" not in result
    assert checks(result)["仓库状态"] == "skipped" and checks(result)["全量测试"] == "skipped"
    assert result["integration"]["status"] == "skipped"  # 没跑测试，不记 passed
    assert checks(result)["子任务整合"] == "passed"
    assert result["integration"]["branch"] == "" and result["integration"]["files"] == []
    assert lifecycle.delivery(plain, {**result, "review_id": None}, lambda d: {}) == "unverified"


def test_non_git_build_and_tests(tmp_path, reviews):
    plain = tmp_path / "plain"
    plain.mkdir()
    result = run(make_task(tmp_path, plain, "print('ok')", git_repo=False,
                           build=[[PY, "-c", "pass"]], tests=[[PY, "-c", "pass"]]))
    assert result["status"] == "succeeded" and result["validation"] == "passed"
    assert checks(result)["构建"] == "passed" and checks(result)["验收后复查"] == "skipped"
    assert result["integration"]["status"] == "passed"


def test_build_only_is_skipped_overall(tmp_path, repo, reviews):
    result = run(make_task(tmp_path, repo, WRITE, build=[[PY, "-c", "pass"]]))
    assert result["status"] == "succeeded" and "validation" not in result
    assert checks(result)["构建"] == "passed" and checks(result)["全量测试"] == "skipped"
    assert checks(result)["验收后复查"] == "passed" and result["integration"]["status"] == "skipped"
    assert reviews == ["lead1"]


def test_known_git_unreadable_fails(tmp_path, repo, reviews):
    script = "import shutil; shutil.rmtree('.git')"
    result = run(make_task(tmp_path, repo, script, tests=[[PY, "-c", "pass"]]))
    assert result["status"] == "failed" and checks(result)["仓库状态"] == "failed"
    assert result["integration"]["status"] == "failed" and "validation" not in result and not reviews


def test_known_git_by_root_only(tmp_path, reviews):
    plain = tmp_path / "plain"
    plain.mkdir()
    result = run(make_task(tmp_path, plain, "pass", git_repo=False, git_root=str(plain)))
    assert result["status"] == "failed" and checks(result)["仓库状态"] == "failed" and not reviews


# 命令先给 Runner（同进程内的 pytest）发 SIGTERM，再长时间睡眠；取消必须及时停掉它
CANCEL = "import os, signal, time; os.kill(os.getppid(), signal.SIGTERM); time.sleep(60)"


@pytest.mark.parametrize("phase", ["build", "tests"])
def test_cancel_stops_long_command(tmp_path, repo, reviews, phase):
    ran = tmp_path / "after"
    later = [[PY, "-c", f"open({str(ran)!r}, 'w')"]]
    cmds = {"build": [[PY, "-c", CANCEL]], "tests": [[PY, "-c", CANCEL]] + later}
    if phase == "build":
        cmds["tests"] = later
    started = time.time()
    result = run(make_task(tmp_path, repo, WRITE, timeout=120, build=cmds["build"] if phase == "build" else (),
                           tests=cmds["tests"]))
    assert time.time() - started < 30
    assert result["status"] == "cancelled" and not ran.exists() and not reviews and "review_id" not in result
    assert checks(result)["构建" if phase == "build" else "全量测试"] == "failed"
    assert result["integration"]["status"] == "failed"


def test_log_io_failure_is_structured(tmp_path, repo, reviews):
    task_dir = make_task(tmp_path, repo, WRITE, build=[[PY, "-c", "pass"]], tests=[[PY, "-c", "pass"]])
    (task_dir / "build.log").mkdir()  # 无法以文件打开
    result = run(task_dir)
    assert result["status"] == "failed" and checks(result)["构建"] == "failed"
    build = next(c for c in result["integration"]["checks"] if c["name"] == "构建")
    assert "日志无法写入" in build["detail"]
    assert "validation" not in result and not reviews


def test_stage_crash_is_structured(tmp_path, repo, reviews, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full SECRET")
    monkeypatch.setattr(integration, "stage", boom)
    result = run(make_task(tmp_path, repo, WRITE))
    assert result["status"] == "failed" and result["integration"]["status"] == "failed"
    assert "SECRET" not in json.dumps(result) and not reviews


def test_build_timeout(tmp_path, repo, reviews):
    started = time.time()
    result = run(make_task(tmp_path, repo, WRITE, timeout=3, build=[[PY, "-c", "import time; time.sleep(60)"]]))
    assert result["status"] == "timeout" and checks(result)["构建"] == "failed"
    assert time.time() - started < 30 and not reviews


def test_sandbox_wraps_build_and_tests(tmp_path, repo, reviews, monkeypatch):
    from agent_hub import sandbox
    wrapped = []
    monkeypatch.setattr(sandbox, "wrap", lambda cmd, profile: wrapped.append(cmd) or cmd)
    result = run(make_task(tmp_path, repo, WRITE, sandboxed=True,
                           build=[[PY, "-c", "pass"]], tests=[[PY, "-c", "pass"]]))
    assert result["status"] == "succeeded" and len(wrapped) == 2


def test_failed_lead_skips_stage(tmp_path, repo, reviews):
    result = run(make_task(tmp_path, repo, "exit(1)", tests=[[PY, "-c", "pass"]]))
    assert result["status"] == "failed" and result["integration"]["status"] == "skipped"
    assert "validation" not in result


def test_history_and_policy():
    old = {"status": "succeeded", "validation": "passed", "review_skipped": "没有代码改动"}
    assert lifecycle.delivery(Path("/nonexistent/x"), old, lambda d: {}) == "passed"
    failed = {**old, "integration": {"status": "failed"}}
    assert lifecycle.delivery(Path("/nonexistent/x"), failed, lambda d: {}) == "failed"


def test_policy_build(tmp_path):
    home = tmp_path
    (home / "projects.json").write_text(json.dumps({"/p": {"build": [["make"]], "tests": [["make", "test"]]}}))
    assert lifecycle.policy(home, Path("/p"))["build"] == [["make"]]
    for bad in ("make", [[]], [["make", ""]]):
        (home / "projects.json").write_text(json.dumps({"/p": {"build": bad}}))
        with pytest.raises(ValueError):
            lifecycle.policy(home, Path("/p"))
