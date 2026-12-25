"""Plan3 A4：同一主任务的相关事项一次提交、逐项记录；跨轮次沿用已明确的 L2 答复；L3 不被沿用或自动批准。"""
import json
from types import SimpleNamespace

import pytest

from agent_hub import hub, intervention

KEY = lambda i: f"20261225-1000{i:02d}-kiro-{i:06d}"  # noqa: E731


def record(home, i, result, **meta):
    d = home / "tasks" / KEY(i)
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"worker": "kiro", "role": "lead", "prompt": "整理归档", "cwd": "/w",
                                             "created_at": i, "agent_root": KEY(1), **meta}))
    (d / "result.json").write_text(json.dumps({"status": "succeeded", "needs_human": True, **result}))


ISSUES = [dict(question="归档包放在哪里？", level="L2", action="user", reason="业务选择", evidence="e", options=["A: 本地", "B: 外部盘"]),
          dict(question="保留哪些目录？", level="L2", action="user", reason="业务选择", evidence="e", options=["A: 三个", "B: 不保留"]),
          dict(question="是否删除原目录？", level="L3", action="approval", reason="不可撤销", evidence="e")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(hub, "continue_task", lambda tid, prompt, *a, **k: calls.append((tid, prompt, k))
                        or {"task_id": KEY(90 + len(calls))})
    return SimpleNamespace(home=tmp_path), calls


def answers(items, **override):
    out = []
    for i in items:
        a = dict(decision_id=i["decision_id"], revision=i["revision"])
        a.update(dict(action="answer", answer="批准删除", confirmed=True) if i["level"] == "L3"
                 else dict(action="choose", answer=i["options"][0]))
        out.append(a)
    return out


def test_group_submit_once_and_l3_needs_own_confirmation(env):
    s, calls = env
    record(s.home, 1, dict(hub_issues=ISSUES))
    items = intervention.inbox(s)
    assert len(items) == 3
    bad = answers(items)
    for a in bad:
        if a.get("confirmed"):
            a["confirmed"] = False
    with pytest.raises(Exception, match="授权"):
        intervention.respond_many(s, KEY(1), bad, "g1")
    assert calls == [] and len(intervention.inbox(s)) == 3  # 整体校验失败，不写入任何答复
    done = intervention.respond_many(s, KEY(1), answers(items), "g2")
    assert {d["state"] for d in done} == {"dispatched"} and len(calls) == 1
    assert intervention.inbox(s) == []
    again = intervention.respond_many(s, KEY(1), answers(items), "g2")  # 重复提交：幂等，不再投递
    assert len(calls) == 1 and {d["state"] for d in again} == {"dispatched"}


def test_reask_same_l2_reuses_answer_once(env):
    s, calls = env
    record(s.home, 1, dict(hub_issues=ISSUES[:1]))
    item, = intervention.inbox(s)
    intervention.respond_many(s, KEY(1), answers([item]), "g1")
    assert len(calls) == 1
    record(s.home, 2, dict(hub_issues=ISSUES[:1]), continue_of=KEY(1), decision_batch="x")
    shown, = intervention.inbox(s)
    assert shown["previous"]["answer"] == "A: 本地"
    intervention.drain(s, KEY(1))
    assert len(calls) == 2 and "A: 本地" in calls[1][1]  # 沿用上一轮答复投递一次
    record(s.home, 3, dict(hub_issues=ISSUES[:1]), continue_of=KEY(2))
    intervention.drain(s, KEY(1))
    assert len(calls) == 2  # 沿用过的答复不再沿用，交给用户
    assert len(intervention.inbox(s)) == 1


def test_reask_l3_is_never_reused(env):
    s, calls = env
    record(s.home, 1, dict(hub_issues=ISSUES[2:]))
    item, = intervention.inbox(s)
    intervention.respond_many(s, KEY(1), answers([item]), "g1")
    record(s.home, 2, dict(hub_issues=ISSUES[2:]), continue_of=KEY(1))
    intervention.drain(s, KEY(1))
    assert len(calls) == 1
    shown, = intervention.inbox(s)
    assert shown["level"] == "L3" and shown["previous"]["answer"] == "批准删除"


def test_other_main_tasks_are_not_merged(env):
    s, _ = env
    record(s.home, 1, dict(hub_issues=ISSUES[:1]))
    record(s.home, 5, dict(hub_issues=ISSUES[:1]), agent_root=KEY(5))
    items = intervention.inbox(s)
    assert len(items) == 2 and len({i["main_id"] for i in items}) == 2
    with pytest.raises(hub.HubError):
        intervention.respond_many(s, KEY(1), answers(items), "g1")


def test_reask_with_changed_scope_is_not_reused(env):
    """审查 major：同一问句但证据 / 范围变化（例如目录数 37→38），不沿用旧答复。"""
    s, calls = env
    record(s.home, 1, dict(hub_issues=ISSUES[:1]))
    item, = intervention.inbox(s)
    intervention.respond_many(s, KEY(1), answers([item]), "g1")
    record(s.home, 2, dict(hub_issues=[dict(ISSUES[0], evidence="范围扩大到 38 个目录")]), continue_of=KEY(1))
    shown, = intervention.inbox(s)
    assert shown["previous"]["same_scope"] is False
    intervention.drain(s, KEY(1))
    assert len(calls) == 1
