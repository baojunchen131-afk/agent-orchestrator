"""Offline checks for scripts/live_multibatch.py. No CLI or model is invoked."""
import copy
import json
from pathlib import Path
import runpy
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_multibatch.py"
sys.path.insert(0, str(SCRIPT.parent))
import live_multibatch as lm  # noqa: E402
from agent_hub import config, hub, intervention, main_detail  # noqa: E402

MAIN = "20261218-000000-aaaaaa"
UNIT = "20261218-000001-bbbbbb"
REVIEW = "20261218-000002-cccccc"
BATCH = ["batch-one", "batch-two"]


def _row(units=()):
    return dict(main_id=MAIN, current_id=MAIN, lead_id=MAIN, units=list(units), needs_attention=True,
                attempts=[dict(task_id=MAIN, worker="kiro", role="lead", status="running")])


def _item(index, **extra):
    want = lm.BATCHES[index]
    return {**dict(decision_id=f"d{index}", main_id=MAIN, target=MAIN, state="pending", revision=1,
                   question=want["question"], level="L2", action="user", options=list(want["options"]),
                   unit_ids=[]), **extra}


def test_prompt_asks_two_batches_before_one_kiro_worker():
    first, second = (lm.PROMPT.index(b["question"]) for b in lm.BATCHES)
    assert first < second < lm.PROMPT.index("worker=kiro-worker")
    assert lm.PROMPT.count("delegate_task") == 1 and "不传 unit_ids" in lm.PROMPT
    assert lm.EXPECTED == "绿色/大号" and all(b["answer"] in b["options"] for b in lm.BATCHES)
    assert lm.BATCHES[0]["question"] != lm.BATCHES[1]["question"]


def test_pick_answers_expected_batches_in_order():
    decision, body = lm.pick(_row(), [_item(0)], [], MAIN)
    assert decision == "d0" and body == dict(main_id=MAIN, revision=1, request_id="fixture-batch-1",
                                             action="choose", answer="绿色")
    decision, body = lm.pick(_row(), [_item(1, revision=3)], ["d0"], MAIN)
    assert decision == "d1" and body["answer"] == "大号" and body["revision"] == 3
    assert body["request_id"] == "fixture-batch-2"


@pytest.mark.parametrize("change", [
    dict(question="其他问题？"), dict(level="L3"), dict(level="L1"), dict(action="approval"),
    dict(options=["绿色", "蓝色"]), dict(options=["蓝色", "绿色", "红色"]), dict(unit_ids=[UNIT]),
    dict(main_id="other"), dict(target="other"), dict(state="deferred"),
])
def test_pick_rejects_mismatched_item(change):
    with pytest.raises(RuntimeError, match="no response sent"):
        lm.pick(_row(), [dict(_item(0), **change)], [], MAIN)


def test_pick_rejects_wrong_order_scope_and_extra_items():
    cases = [
        (_row(), [_item(1)], []),  # 第二批先到
        (_row(), [_item(0)], ["d0"]),  # 第一批重复
        (_row(), [_item(0), _item(1)], []),  # 合并成一批
        (_row(), [], []),
        (_row([dict(unit_id=UNIT)]), [_item(0)], []),  # 已拆解
        (dict(_row(), current_id="other"), [_item(0)], []),
        (_row(), [_item(0)], ["d0", "d1"]),  # 两批之后的新事项
    ]
    for row, items, answered in cases:
        with pytest.raises(RuntimeError, match="no response sent"):
            lm.pick(row, items, answered, MAIN)


def test_run_answers_only_two_batches(monkeypatch, tmp_path):
    rows = [_row(), _row(), _row(), _row(), dict(_row(), needs_attention=False)]
    inboxes = [[_item(0)], [], [_item(1, revision=1)], []]
    sent, verified = [], []
    monkeypatch.setattr(lm.live_decisions, "setup", lambda check: (("settings", check), tmp_path / "project"))
    monkeypatch.setattr(hub, "delegate", lambda worker, prompt, cwd, timeout, settings, **kw: (
        sent.append(("delegate", worker, kw)) or {"task_id": MAIN}))

    def find(settings, main):
        row = rows.pop(0) if rows else dict(_row(), needs_attention=False)
        if not rows:
            row["attempts"] = [dict(row["attempts"][0], status="succeeded")]
        return row

    monkeypatch.setattr(main_detail, "find", find)
    monkeypatch.setattr(intervention, "inbox", lambda settings: inboxes.pop(0))
    monkeypatch.setattr(intervention, "respond", lambda s, d, body: sent.append((d, body["answer"])) or {"state": "queued"})
    monkeypatch.setattr(lm, "verify", lambda *args: verified.append(args))
    monkeypatch.setattr(lm.time, "sleep", lambda _: None)
    lm.run()
    assert sent[0] == ("delegate", "kiro", dict(source="web", reviewer="claude", preferred_worker="kiro"))
    assert sent[1:] == [("d0", "绿色"), ("d1", "大号")]
    assert verified == [(("settings", lm.CHECK), tmp_path / "project", MAIN)] and not inboxes


def test_run_refuses_unexpected_item(monkeypatch, tmp_path):
    monkeypatch.setattr(lm.live_decisions, "setup", lambda check: (None, tmp_path))
    monkeypatch.setattr(hub, "delegate", lambda *a, **kw: {"task_id": MAIN})
    monkeypatch.setattr(main_detail, "find", lambda s, m: _row())
    monkeypatch.setattr(intervention, "inbox", lambda s: [_item(0, question="是否删除数据？")])
    monkeypatch.setattr(intervention, "respond", lambda *a: pytest.fail("must not answer"))
    with pytest.raises(RuntimeError, match="no response sent"):
        lm.run()


class Fixture:
    """伪造一个已完成的 Hub 记录，供只读复核使用。"""

    def __init__(self, base):
        self.home, self.project = base / "hub", base / "project"
        (self.home / "decisions").mkdir(parents=True)
        (self.home / "tasks" / MAIN).mkdir(parents=True)
        self.project.mkdir()
        (self.project / "check.py").write_text(lm.CHECK)
        self.settings = type("S", (), {"home": self.home})()
        items = [dict(_item(i), state="dispatched", received_by=MAIN, answer=b["answer"], response="choose",
                      batch=BATCH[i], revision=2) for i, b in enumerate(lm.BATCHES)]
        self.detail = dict(
            main_id=MAIN, current_id=MAIN, lead_id=MAIN, review_id=REVIEW, needs_attention=False, state="completed",
            report={"completed": True}, decisions=items,
            units=[dict(unit_id=UNIT, task_id=UNIT, done=True, attempt_count=1, worker="kiro")],
            attempts=[dict(task_id=MAIN, worker="kiro", role="lead", status="succeeded"),
                      dict(task_id=UNIT, worker="kiro", role="child", status="succeeded", unit_id=UNIT),
                      dict(task_id=REVIEW, worker="claude", role="review", status="succeeded")])
        self.store = dict(
            items={i["decision_id"]: i for i in items}, requests={"fixture-batch-1": "x", "fixture-batch-2": "y"},
            receipts={MAIN: {"r1": BATCH[0], "r2": BATCH[1]}}, acknowledged={MAIN: BATCH[1]},
            events=[dict(title="主控请求人工决定", detail="q1", at=1.0),
                    dict(title="运行中主控已确认答复", detail=BATCH[0], at=2.0),
                    dict(title="主控请求人工决定", detail="q2", at=3.0),
                    dict(title="运行中主控已确认答复", detail=BATCH[1], at=4.0)])
        self.tasks = {MAIN: dict(worker="kiro", status="succeeded", validation="passed",
                                 validation_tail="PASS 绿色/大号\n"),
                      REVIEW: dict(worker="claude", status="succeeded", verdict_value="pass")}
        self.meta = {UNIT: {"created_at": 5.0}}
        self.pending = []

    def install(self, monkeypatch):
        monkeypatch.setattr(main_detail, "build", lambda s, m: copy.deepcopy(self.detail))
        monkeypatch.setattr(hub, "get", lambda tid, s: copy.deepcopy(self.tasks[tid]))
        monkeypatch.setattr(hub, "_status", lambda path: copy.deepcopy(self.tasks[path.name]))
        monkeypatch.setattr(hub, "_safe_meta", lambda path: copy.deepcopy(self.meta[path.name]))
        monkeypatch.setattr(intervention, "inbox", lambda s: list(self.pending))
        (self.home / "decisions" / (MAIN + ".json")).write_text(json.dumps(self.store, ensure_ascii=False))


def test_verify_accepts_two_batch_delivery(monkeypatch, tmp_path, capsys):
    fx = Fixture(tmp_path)
    fx.install(monkeypatch)
    lm.verify(fx.settings, fx.project, MAIN)
    assert capsys.readouterr().out.strip() == f"PASS {MAIN} batch-one batch-two"


def _same_batch(fx):
    fx.detail["decisions"][1]["batch"] = BATCH[0]


def _resumed(fx):
    fx.tasks[MAIN]["resumes"] = [{"offset": 1}]


def _second_lead(fx):
    fx.detail["attempts"].append(dict(task_id="x", worker="kiro", role="lead", status="succeeded"))


def _received_by_other(fx):
    fx.detail["decisions"][0]["received_by"] = "other"


def _wrong_answer(fx):
    fx.detail["decisions"][1]["answer"] = "小号"


def _unit_scope(fx):
    fx.detail["decisions"][0]["unit_ids"] = [UNIT]


def _early_worker(fx):
    fx.meta[UNIT]["created_at"] = 3.5


def _ack_order(fx):
    fx.store["events"][1]["detail"], fx.store["events"][3]["detail"] = BATCH[1], BATCH[0]


def _missing_receipt(fx):
    fx.store["receipts"][MAIN] = {"r1": BATCH[0]}


def _extra_decision(fx):
    fx.detail["decisions"].append(dict(fx.detail["decisions"][0], question="其他？", decision_id="d9"))


def _pending(fx):
    fx.pending.append(_item(0))


def _leftover_live(fx):
    (fx.home / "tasks" / MAIN / "live-decisions.json").write_text("[]")


def _review_fail(fx):
    fx.tasks[REVIEW]["verdict_value"] = "fail"


def _review_worker(fx):
    fx.tasks[REVIEW]["worker"] = "codex"


def _test_tail(fx):
    fx.tasks[MAIN]["validation_tail"] = "PASS 绿色/小号"


def _test_failed(fx):
    fx.tasks[MAIN]["validation"] = "failed"


def _two_attempts(fx):
    fx.detail["attempts"].append(dict(task_id="y", worker="kiro", role="child", status="succeeded", unit_id=UNIT))


def _not_completed(fx):
    fx.detail["report"]["completed"] = False


def _check_changed(fx):
    (fx.project / "check.py").write_text("print('PASS 绿色/大号')\n")


@pytest.mark.parametrize("breaker", [
    _same_batch, _resumed, _second_lead, _received_by_other, _wrong_answer, _unit_scope, _early_worker,
    _ack_order, _missing_receipt, _extra_decision, _pending, _leftover_live, _review_fail, _review_worker,
    _test_tail, _test_failed, _two_attempts, _not_completed, _check_changed,
])
def test_verify_rejects(monkeypatch, tmp_path, breaker):
    fx = Fixture(tmp_path)
    breaker(fx)
    fx.install(monkeypatch)
    with pytest.raises(AssertionError):
        lm.verify(fx.settings, fx.project, MAIN)


def test_cli_verify_is_read_only(monkeypatch, tmp_path, capsys):
    fx = Fixture(tmp_path)
    fx.install(monkeypatch)
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Settings:
        home: Path

    monkeypatch.setattr(config, "load_settings", lambda: Settings(Path("/nonexistent")))
    monkeypatch.setattr(hub, "delegate", lambda *a, **kw: pytest.fail("verify must not dispatch"))
    monkeypatch.setattr(intervention, "respond", lambda *a, **kw: pytest.fail("verify must not answer"))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--verify", str(tmp_path)])
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert capsys.readouterr().out.strip() == f"PASS {MAIN} batch-one batch-two"


def test_pick_matches_real_exchange_items(tmp_path, monkeypatch):
    """用真实 exchange、inbox 和 respond 走完两批，确认严格比对与 Hub 的事项结构一致。"""
    import time
    from agent_hub import live_decisions
    from agent_hub.config import Settings
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(home=tmp_path / "home", allowed_roots=(work.resolve(),))
    lead = hub.tasks_dir(settings) / "20261216-151515-kiro-000001"
    lead.mkdir(parents=True)
    (lead / "meta.json").write_text(json.dumps(dict(id=lead.name, worker="kiro", created_at=time.time(), cwd=str(work),
                                                    prompt="sample", timeout_s=10, argv=[sys.executable, "-c", "pass"])))
    monkeypatch.setenv(hub.PARENT_ENV, lead.name)
    answered, batches = [], []
    for want in lm.BATCHES:
        question = {k: want[k] for k in ("question", "options", "evidence", "reason")}
        assert live_decisions.exchange(settings, [dict(question, level="L2", action="user")])["state"] == "pending"
        row = main_detail.find(settings, lead.name)
        decision, body = lm.pick(row, intervention.inbox(settings), answered, lead.name)
        assert intervention.respond(settings, decision, body)["state"] == "queued"
        answered.append(decision)
        assert not intervention.inbox(settings)
        reply = live_decisions.exchange(settings)
        assert reply["state"] == "ready" and reply["recovery"] is None
        assert [a["answer"] for a in reply["answers"]] == [want["answer"]]
        assert live_decisions.exchange(settings, ack_batch=reply["batch"])["state"] == "acknowledged"
        batches.append(reply["batch"])
    store = json.loads((settings.home / "decisions" / (lead.name + ".json")).read_text())
    assert len(set(batches)) == 2 and sorted(store["receipts"][lead.name].values()) == sorted(batches)
    assert all(i["state"] == "dispatched" and i["received_by"] == lead.name for i in store["items"].values())
    with pytest.raises(RuntimeError, match="no response sent"):
        lm.pick(main_detail.find(settings, lead.name), [_item(0)], answered, lead.name)
