"""Opt-in real provider test. One Kiro lead receives two fixed synthetic L2 batches in the same run.

The lead asks both questions before decomposition (no unit_ids), acknowledges each batch, then
delegates one Kiro worker. The reviewer is claude-bailian. Only the two expected items are answered.
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_decisions  # noqa: E402  复用临时 Hub、项目和主控配置
from agent_hub import config, hub, intervention, main_detail  # noqa: E402

BATCHES = (
    dict(question="演示标签颜色用蓝色还是绿色？", options=["蓝色", "绿色"], answer="绿色",
         evidence="测试允许两种颜色", reason="颜色属于产品偏好需要用户选择"),
    dict(question="演示标签尺寸用小号还是大号？", options=["小号", "大号"], answer="大号",
         evidence="测试允许两种尺寸", reason="尺寸属于产品偏好需要用户选择"),
)
EXPECTED = "/".join(b["answer"] for b in BATCHES)
CHECK = """from label import label
color, size = label().split('/')
assert color in ('蓝色', '绿色') and size in ('小号', '大号')
print('PASS', label())
"""


def _ask(step, batch):
    return (f"{step}. 调用 decision_exchange，questions 为只含一个对象的数组，question 严格为“{batch['question']}”，"
            f"level=L2，action=user，evidence={batch['evidence']}，reason={batch['reason']}，"
            f"options={json.dumps(batch['options'], ensure_ascii=False)}，不传 unit_ids。"
            "测试程序会立即回答。之后用空参数 decision_exchange 查询，若 pending 等 2 秒再查询，最多 30 次。"
            "ready 后记下答复，用 ack_batch 传返回的 batch 确认。仍 pending 则如实报告失败并结束，不要猜测答复。")


PROMPT = f"""临时项目验收。最终交付 label.py，提供无参数函数 label()，返回“颜色/尺寸”格式的中文字符串，两部分均为用户选定值。
必须按顺序调用 agent-hub MCP，不能自己代写。禁止改 check.py、提交、安装依赖、创建工作树或访问其他项目。
派发子任务前先逐批确认两项产品偏好，一批确认后再提交下一批，不要合并成一批。
{_ask(1, BATCHES[0])}
{_ask(2, BATCHES[1])}
3. 两批都确认后调用一次 delegate_task，worker=kiro-worker，cwd 为目标目录绝对路径，isolate=false。
要求只新建 label.py，label() 返回“第一批答复/第二批答复”，不运行其他命令。wait_task 到完成。
4. 核实文件，运行 python3 -B check.py。已确认的问题不再上报，不提出其他需要用户决定的事项。如工具失败如实报告。"""


def pick(row, items, answered, main):
    """严格比对下一批的固定问题。返回待发送的答复，不符合时抛错且不答复。"""
    if len(answered) >= len(BATCHES):
        raise RuntimeError(f"Unexpected extra decision, no response sent: {items}")
    if len(items) != 1:
        raise RuntimeError(f"Unexpected number of decisions, no response sent: {items}")
    item, = items
    want = BATCHES[len(answered)]
    if (row["main_id"] != main or row["current_id"] != main or row["lead_id"] != main or row["units"]
            or item.get("main_id") != main or item.get("target") != main or item.get("state") != "pending"
            or item.get("question") != want["question"] or item.get("level") != "L2"
            or item.get("action") != "user" or item.get("options") != want["options"]
            or item.get("unit_ids") != [] or item.get("decision_id") in answered):
        raise RuntimeError(f"Unexpected decision, no response sent: {item}")
    return item["decision_id"], dict(main_id=main, revision=item["revision"], request_id=f"fixture-batch-{len(answered) + 1}",
                                     action="choose", answer=want["answer"])


def run():
    settings, project = live_decisions.setup(CHECK)
    print(project.parent, flush=True)
    main = hub.delegate("kiro", PROMPT, str(project), 900, settings, source="web",
                        reviewer="claude", preferred_worker="kiro")["task_id"]
    print(main, flush=True)
    answered = []
    previous = None
    start = time.monotonic()
    while time.monotonic() - start < 1800:
        row = main_detail.find(settings, main)
        state = [(a["worker"], a["role"], a["status"]) for a in row["attempts"]]
        if state != previous:
            print(state, flush=True)
            previous = state
        items = intervention.inbox(settings) if row["needs_attention"] else []
        if items:
            decision, body = pick(row, items, answered, main)
            receipt = intervention.respond(settings, decision, body)
            answered.append(decision)
            print("Response", len(answered), receipt["state"], flush=True)
            continue
        if not any(a["status"] == "running" for a in row["attempts"]):
            break
        time.sleep(1)
    verify(settings, project, main)


def verify(settings, project, main):
    """只读复核。不调用任何 CLI。"""
    detail = main_detail.build(settings, main)
    assert detail["report"]["completed"], (detail["state"], detail.get("error"), detail.get("review_skipped"))
    assert detail["current_id"] == main and detail["lead_id"] == main and not detail["needs_attention"]
    leads = [a for a in detail["attempts"] if a["role"] == "lead"]
    assert [a["task_id"] for a in leads] == [main] and leads[0]["worker"] == "kiro", leads
    assert not hub.get(main, settings).get("resumes"), "Lead was resumed, not the same run"
    store = json.loads((settings.home / "decisions" / (main + ".json")).read_text(encoding="utf-8"))
    by_question = {i["question"]: i for i in detail["decisions"]}
    assert len(detail["decisions"]) == len(BATCHES) and set(by_question) == {b["question"] for b in BATCHES}
    batches = []
    for want in BATCHES:
        item = by_question[want["question"]]
        assert item["state"] == "dispatched" and item.get("received_by") == main, item
        assert item["answer"] == want["answer"] and item["response"] == "choose", item
        assert item["level"] == "L2" and item["options"] == want["options"] and item["unit_ids"] == [], item
        assert item["main_id"] == main and item["target"] == main and not item.get("resume_id"), item
        batches.append(item["batch"])
    receipts = store.get("receipts", {}).get(main, {})
    assert len(set(batches)) == 2 and sorted(receipts.values()) == sorted(batches), (batches, receipts)
    assert store["acknowledged"][main] == batches[1]
    assert sorted(store["requests"]) == ["fixture-batch-1", "fixture-batch-2"]
    acks = [e for e in store["events"] if e["title"] == "运行中主控已确认答复"]
    assert [e["detail"] for e in acks] == batches, "Batches were not acknowledged in order"
    unit, = detail["units"]
    attempts = [a for a in detail["attempts"] if a["role"] not in ("lead", "review")]
    assert [a["task_id"] for a in attempts] == [unit["task_id"]], attempts
    assert unit["done"] and unit["attempt_count"] == 1 and unit["worker"] == "kiro"
    assert attempts[0]["status"] == "succeeded"
    created = hub._safe_meta(settings.home / "tasks" / unit["task_id"])["created_at"]
    assert created > acks[-1]["at"], "Worker was dispatched before both batches were confirmed"
    review = hub.get(detail["review_id"], settings)
    assert review["worker"] == "claude" and review["status"] == "succeeded"
    assert hub._status(settings.home / "tasks" / detail["review_id"]).get("verdict_value") == "pass"
    current = hub.get(main, settings)
    assert current["validation"] == "passed", current.get("validation")
    assert current["validation_tail"].strip() == f"PASS {EXPECTED}", current["validation_tail"]
    assert (project / "check.py").read_text() == CHECK
    assert not intervention.inbox(settings)
    assert not (settings.home / "tasks" / main / "live-decisions.json").exists()
    print("PASS", main, " ".join(batches), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", type=Path, help="Recheck a previous test directory without invoking any CLI")
    args = parser.parse_args()
    if args.verify:
        base = args.verify.resolve(strict=True)
        settings = replace(config.load_settings(), home=base / "hub")
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        verify(settings, base / "project", main)
    else:
        run()
