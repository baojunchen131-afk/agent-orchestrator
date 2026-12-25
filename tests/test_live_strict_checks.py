"""F4：加强版真实验收的判定逻辑。合格的事实全部通过；串行执行、共用工作目录、缺少证据、
没有阻断、终审过期等错误记录必须被识别为失败。只测判定函数，不调用任何 CLI。"""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import live_plan2_strict as strict  # noqa: E402

PROJECT = "/tmp/hub-x/project"
METRICS = ["sales", "refunds", "count", "max_sale", "min_sale", "customers"]


def good():
    workers = []
    for i, name in enumerate(METRICS):  # 两批：前 4 个同时执行，后 2 个在名额释放后执行
        start = 100 + (0 if i < 4 else 60)
        workers.append({"task_id": f"20261224-1000{i:02d}-kiro-00000{i}", "worker": "kiro", "kind": name,
                        "status": "succeeded", "isolated": True, "created_at": start - 5,
                        "cwd": f"{PROJECT}/.agent-hub-worktrees/20261224-1000{i:02d}-kiro-00000{i}",
                        "timing": {"runner_started_at": start - 1, "worker_started_at": start, "worker_exited_at": start + 50},
                        "resumes": [], "worktree_registered": True, "branch_exists": True})
    workers.append({"task_id": "20261224-100100-kiro-0000aa", "worker": "kiro", "kind": "export", "status": "succeeded",
                    "isolated": True, "cwd": f"{PROJECT}/.agent-hub-worktrees/20261224-100100-kiro-0000aa",
                    "created_at": 400, "timing": {"runner_started_at": 401, "worker_started_at": 402, "worker_exited_at": 800},
                    "resumes": [{"kind": "timeout"}], "worktree_registered": False, "branch_exists": True})
    inj = workers[3]["task_id"]
    return {
        "project": PROJECT, "max_running": 4, "workers": workers, "codex_used": False,
        "leads": [{"task_id": "20261224-095900-kiro-l00001", "worker": "kiro", "status": "failed", "created_at": 90,
                   "finished_at": 300, "unintegrated": {inj: "max_sale_notes.md 尚未整合到主工作区"}},
                  {"task_id": "20261224-100500-kiro-l00002", "worker": "kiro", "status": "succeeded", "created_at": 310,
                   "finished_at": 350},
                  {"task_id": "20261224-100600-kiro-l00003", "worker": "kiro", "status": "succeeded", "created_at": 360,
                   "finished_at": 900}],
        "reviews": [{"task_id": "20261224-101500-claude-r00001", "worker": "claude", "verdict": "pass", "stale": None,
                     "current": True, "created_at": 910}],
        "injected": {"task_id": inj, "file": "max_sale_notes.md"}, "integrated_file_in_repo": True,
        "validation": "passed", "validation_tail": "PASS 210 30 export",
        "decisions": [["dispatched", strict.base.ANSWER]], "requests": ["plan2-refund"],
        "changes": [["c1", "dispatched"]], "state": "completed", "delivery": "passed", "inbox": 0, "check_unchanged": True,
    }


def failed(facts):
    return {name for name, ok, _ in strict.evaluate(facts) if not ok}


def test_good_facts_pass():
    assert failed(good()) == set()


def _serial(f):
    for i, w in enumerate(w for w in f["workers"] if w["kind"] != "export"):
        w["timing"].update(worker_started_at=100 + i * 60, worker_exited_at=150 + i * 60)


def _over(f):
    for w in f["workers"]:
        w["timing"].update(worker_started_at=100, worker_exited_at=150)


def _shared(f):
    f["workers"][1]["cwd"] = f["workers"][0]["cwd"]


def _main_repo(f):
    f["workers"][2]["cwd"] = PROJECT


def _no_git(f):
    f["workers"][0].update(worktree_registered=False, branch_exists=False)


def _no_timing(f):
    f["workers"][0]["timing"] = None


def _no_block(f):
    f["leads"][0].update(status="succeeded", unintegrated=None)


def _wrong_file(f):
    f["leads"][0]["unintegrated"] = {f["injected"]["task_id"]: "other.py 尚未整合到主工作区"}


def _stale_review(f):
    f["reviews"][0]["stale"] = "a.py 在审查后被修改"


def _old_review(f):
    f["reviews"][0]["created_at"] = 200  # 终审早于阻断，续跑后没有重新终审


def _rerun(f):
    f["workers"].append({**copy.deepcopy(f["workers"][0]), "task_id": "20261224-100700-kiro-dup001",
                         "cwd": f"{PROJECT}/.agent-hub-worktrees/dup"})


def _no_recovery(f):
    f["workers"][-1]["resumes"] = []


def _codex(f):
    f["codex_used"] = True


def _no_evidence(f):
    for key in ("validation", "decisions", "injected"):
        f.pop(key)


@pytest.mark.parametrize("break_it, expected", [
    (_serial, "真实并发"), (_over, "真实并发"), (_no_timing, "真实并发"),
    (_shared, "工作树隔离"), (_main_repo, "工作树隔离"), (_no_git, "工作树隔离"),
    (_no_block, "未合入成果被阻断"), (_wrong_file, "未合入成果被阻断"),
    (_stale_review, "续跑后集成测试和终审重新生效"), (_old_review, "续跑后集成测试和终审重新生效"),
    (_rerun, "六项指标各派发一次"), (_no_recovery, "导出子任务"), (_codex, "未调用 Codex"),
    (_no_evidence, "退款口径决策"),
])
def test_bad_facts_fail(break_it, expected):
    facts = good()
    break_it(facts)
    bad = failed(facts)
    assert any(expected in name for name in bad), bad


def test_blocked_metric_may_be_redone_by_retry():
    facts = good()
    blocked = facts["workers"][5]
    facts["leads"][0]["unintegrated"][blocked["task_id"]] = "customers.py 尚未整合到主工作区"
    blocked["status"] = "succeeded"
    facts["workers"].append({**copy.deepcopy(blocked), "task_id": "20261224-100800-kiro-redo01", "created_at": 500,
                             "retry_of": blocked["task_id"], "cwd": f"{PROJECT}/.agent-hub-worktrees/redo01"})
    assert failed(facts) == set()
    facts["workers"][-1]["retry_of"] = None  # 不是按原编号重做
    assert any("六项指标" in n for n in failed(facts))


def test_exit_code_and_evidence_file(tmp_path, capsys):
    out = tmp_path / "e.json"
    assert strict.report(good(), "t", out) is True
    facts = good()
    _serial(facts)
    assert strict.report(facts, "t", tmp_path / "bad.json") is False
    assert '"result": "FAIL"' in (tmp_path / "bad.json").read_text()
    assert strict.report(__import__("json").loads(out.read_text())["facts"], "复核", None) is True
    assert strict.EVIDENCE.name == "plan2-live-strict.json" and strict.EVIDENCE.name != "plan2-live-final.json"


def test_cli_exit_codes(tmp_path):
    import json
    import subprocess
    script = Path(strict.__file__)
    for name, facts, code in (("good", good(), 0), ("serial", None, 1), ("empty", {}, 1)):
        if facts is None:
            facts = good()
            _serial(facts)
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps({"facts": facts}, ensure_ascii=False))
        done = subprocess.run([sys.executable, str(script), "--evidence", str(path)], capture_output=True, text=True,
                              cwd=script.parents[1])
        assert done.returncode == code, (name, done.stdout[-500:], done.stderr[-500:])


def test_empty_delivery_may_be_redone():
    """KB-041：成功但交付为空的指标可以按原编号重做；有产出的成功指标被重派仍判失败。"""
    facts = good()
    first = facts["workers"][1]
    first["changed_files"] = []
    facts["workers"].append({**copy.deepcopy(first), "task_id": "20261224-100900-kiro-redo02", "created_at": 500,
                             "retry_of": first["task_id"], "changed_files": ["refunds.py"], "cwd": f"{PROJECT}/.agent-hub-worktrees/redo02"})
    assert failed(facts) == set()
    first["changed_files"] = ["refunds.py"]
    assert any("六项指标" in n for n in failed(facts))
