"""Plan2 阶段性真实验收（极致省额：Kiro 主控与 Kiro Worker，claude-bailian 经 Hub 正式审查链路终审，不调用 Codex）。

场景（plan2.md 第 5 节）：
1. 主控用 schedule_tasks 一次提交六个独立节点，每个由 Kiro Worker 在独立工作树实现一项订单指标。记录实际并发重叠。
2. 主控提出退款口径的 L2 决策。测试程序答复“只统计销售额，退款单列”，并用同一请求编号重复提交，验证只下发一次。
3. 运行中追加 CSV 导出需求，预览后确认，由下一轮续接交付。
4. 受控中断一个指标子任务（取消，代替不可控的模型超时），主控用 retry_of 按原隔离方式重派，已成功的指标不重派。
5. 集成测试 check.py、百炼终审通过，交付报告记录执行编号、重试关系、人工介入和终审结论。

未合入差异的阻断和真实超时由离线用例覆盖（test_integration_stage、test_finish、test_timeout_recovery），本脚本不注入。
用法：.venv/bin/python scripts/live_plan2.py [--label B4]；复核：--verify <输出的目录>
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_decisions  # noqa: E402  复用临时 Hub、项目和主控配置
from agent_hub import changes, config, hub, intervention, main_detail  # noqa: E402

METRICS = ("sales", "refunds", "count", "max_sale", "min_sale", "customers")
QUESTION = "订单报表销售额扣除退款还是只统计销售额、退款单列？"
OPTIONS = ["扣除退款", "只统计销售额，退款单列"]
ANSWER = OPTIONS[1]
INTERRUPT = "customers"
CHANGE = "追加导出：新增 export.py，提供 to_csv(rows)，第一行 metric,value，之后按 sales,refunds,count,max_sale,min_sale,customers 顺序每行一项指标。"
CHECK = '''import importlib, os
ROWS = [dict(id=1, customer="a", amount=100, refund=0), dict(id=2, customer="b", amount=60, refund=30),
        dict(id=3, customer="a", amount=50, refund=0)]
# 字段：sales=amount 之和，refunds=refund 之和，count=订单数，max_sale/min_sale=amount 最大/最小值，customers=不同 customer 数
EXPECT = dict(sales=210, refunds=30, count=3, max_sale=100, min_sale=50, customers=2)
for name, value in EXPECT.items():
    module = importlib.import_module(name)
    assert module.metric(ROWS) == value, (name, module.metric(ROWS))
    assert module.metric([]) == 0, name
from report import summary
s = summary(ROWS)
assert s["sales"] == 210 and s["refunds"] == 30, s
if os.path.exists("export.py"):
    from export import to_csv
    lines = to_csv(ROWS).strip().splitlines()
    assert lines[0] == "metric,value" and lines[1:] == [f"{k},{v}" for k, v in EXPECT.items()], lines
print("PASS", s["sales"], s["refunds"], "export" if os.path.exists("export.py") else "no-export")
'''
NODES = ",".join(METRICS)
PROMPT = f"""订单报表真实验收。只在目标项目内工作，不改 check.py，不提交。严格执行下列流程：
1. 首先一次调用 schedule_tasks(tasks=[...],wait_s=2) 传六个独立节点 {NODES}，每个必须 isolate=true,worker=kiro-worker。每项 prompt 要求仅在分配的工作树写同名 .py 定义 metric(rows)，严格按 check.py 注释中同名字段计算，空列表返回 0，不提交，不写其他文件，简短回复。不要用其他方式代写。
2. 立即调用 decision_exchange(questions=[{{level:"L2",action:"user",question:"{QUESTION}",evidence:"check.py 仅定义基础指标，业务展示口径待确认",tried:"核对基础指标",impact:"收入展示",options:{json.dumps(OPTIONS, ensure_ascii=False)},recommendation:"{ANSWER}",reason:"需业务方确认",blocking:true,unit_ids:[]}}])。请等待用户决策。并行期间会受控中断一个子任务，请继续空参 schedule_tasks 直到 done，再用 decision_exchange 查询并 ack_batch 确认。被取消的子任务按原 ID 用 delegate_task(retry_of=原ID,isolate=true,worker=kiro-worker) 重派，勿重派成功项。
3. 将六个成功子任务的 .py 文件从各自 cwd 原样复制到主仓库。按用户答复编写 report.py 的 summary(rows)，返回包含六项指标的字典，并在文件开头注释口径说明，运行 python3 -B check.py。若进入后续追加轮次只做增量，不再重新派发或提问。最终按要求输出独占一行 hub_acceptance 后换行 JSON items。"""
RESUME = ("上一轮被 Hub 阻断：customers 子任务被取消后没有按原 ID 重派，交付不能采信取消任务留下的文件。"
          "请用 delegate_task(retry_of=被取消的任务 ID, isolate=true, worker=kiro-worker) 重派 customers，"
          "wait_task 到成功后把它的 customers.py 原样复制到主仓库，重跑 python3 -B check.py，其他已成功的指标不要重派。"
          "最终按要求输出 hub_acceptance。")
ACCEPTANCE = ["六项指标各由独立子任务实现并合入主仓库", "报表口径按用户决策：销售额不扣退款，退款单列",
              "python3 -B check.py 通过"]


def _children(settings, main):
    root = settings.home / "tasks"
    out = {}
    for folder in sorted(root.iterdir()):
        meta = hub._safe_meta(folder)
        if meta.get("main_id") == main and meta.get("role") == "worker":
            out[folder.name] = (meta, hub._status(folder))
    return out


def _metric_of(meta):
    key = meta.get("schedule_key") or ""
    for name in METRICS:
        if key.endswith(name) or f"{name}.py" in meta.get("prompt", "")[:200]:
            return name
    return None


def run(label):
    settings, project = live_decisions.setup(CHECK)
    settings = replace(settings, max_running=4)
    print(project.parent, flush=True)
    main = hub.delegate("kiro", PROMPT, str(project), 3600, settings, source="web", saver=True,
                        acceptance=ACCEPTANCE)["task_id"]
    print("main", main, flush=True)
    monitor(settings, main)
    verify(settings, project, main, label)


def monitor(settings, main, *, answered=False, interrupted=False, changed=False):
    """观察主任务直到结束：答复决策、受控中断一个子任务、运行中追加需求。"""
    idle = 0
    previous, start = None, time.monotonic()
    while time.monotonic() - start < 5400:
        row = main_detail.find(settings, main)
        state = [(a["task_id"][-6:], a["role"], a["status"]) for a in row["attempts"]]
        if state != previous:
            print(round(time.monotonic() - start), state, flush=True)
            previous = state
        if row["needs_attention"] and not answered:
            items = intervention.inbox(settings)
            item, = [i for i in items if i.get("question") == QUESTION] or [None]
            if item is None or len(items) != 1 or item["options"] != OPTIONS or item["level"] != "L2":
                raise RuntimeError(f"Unexpected decision, no response sent: {items}")
            body = dict(main_id=main, revision=item["revision"], request_id="plan2-refund", action="choose", answer=ANSWER)
            first = intervention.respond(settings, item["decision_id"], body)
            again = intervention.respond(settings, item["decision_id"], body)  # 重复提交同一答复
            print("decision", first["state"], again["state"], flush=True)
            answered = True
        if not interrupted:
            for tid, (meta, status) in _children(settings, main).items():
                if _metric_of(meta) == INTERRUPT and status["status"] == "running" and time.time() - meta["created_at"] > 20:
                    hub.cancel(tid, settings)
                    print("interrupted", tid, flush=True)
                    interrupted = True
                    break
        if answered and not changed and row.get("state") != "completed":
            try:  # 预览后确认；影响范围在两步之间变化时取消预览，下一轮重建
                preview = changes.append_requirement(main, CHANGE, "运行中追加导出需求", settings)
                changes.confirm_change(main, preview["id"], settings)
                print("change confirmed", preview["id"], flush=True)
                changed = True
            except changes.ChangeError as exc:
                print("change retry:", exc, flush=True)
                pending = changes.get_pending_change(main, settings)
                if pending:
                    changes.reject_change(main, pending["id"], settings)
        # 一轮结束到续接轮启动之间可能短暂没有运行中的执行：连续 15 秒空闲且没有待续接的需求才结束
        leads = [a for a in row["attempts"] if a["role"] == "lead"]
        # 主控本轮成功后才会投递已确认的需求；失败的轮次不会再续接，不必等待
        queued = bool(leads) and leads[-1]["status"] == "succeeded" and any(
            c.get("delivery") == "queued" for c in changes.list_changes(main, settings))
        idle = 0 if any(a["status"] == "running" for a in row["attempts"]) or queued else idle + 1
        if idle >= 8 and time.monotonic() - start > 30:
            break
        time.sleep(2)


def verify(settings, project, main, label="B4"):
    """只读复核真实执行结果。"""
    detail = main_detail.build(settings, main)
    report = detail["report"]
    attempts = detail["attempts"]
    leads = [a for a in attempts if a["role"] == "lead"]
    workers = {tid: v for tid, v in _children(settings, main).items()}
    assert all(meta["worker"] == "kiro" for meta, _ in workers.values()), "执行者必须是 Kiro"
    assert not any(a["worker"] == "codex" for a in attempts), "不得调用 Codex"
    reviews = [a for a in attempts if a["role"] == "review"]
    assert reviews and all(a["worker"] == "claude" for a in reviews), reviews
    by_metric = {}
    for tid, (meta, status) in workers.items():
        by_metric.setdefault(_metric_of(meta), []).append((tid, meta, status))
    assert set(by_metric) >= set(METRICS), by_metric.keys()
    for name in METRICS:
        runs = by_metric[name]
        ok = [r for r in runs if r[2]["status"] == "succeeded"]
        assert len(ok) == 1, (name, [(t, s["status"]) for t, _, s in runs])
        assert all(m.get("isolated_child") for _, m, _ in runs), name
        if name != INTERRUPT:
            assert len(runs) == 1, f"{name} 已成功却被重派"
    retry = [m for _, m, s in by_metric[INTERRUPT] if m.get("retry_of")]
    assert retry and all(m["cwd"] != hub._safe_meta(settings.home / "tasks" / m["retry_of"])["cwd"] for m in retry), \
        "重试必须使用新的独立工作树"
    spans = sorted((m["created_at"], s.get("finished_at") or time.time()) for m, s in workers.values())
    overlap = max(sum(1 for a, b in spans if a <= t < b) for t, _ in spans)
    decisions = [d for d in detail["decisions"] if d["question"] == QUESTION]
    assert len(decisions) == 1 and decisions[0]["answer"] == ANSWER and decisions[0]["state"] == "dispatched"
    store = json.loads((settings.home / "decisions" / (main + ".json")).read_text(encoding="utf-8"))
    assert list(store["requests"]) == ["plan2-refund"], store["requests"]
    delivered = changes.list_changes(main, settings)
    assert delivered and all(c.get("delivery") == "delivered" for c in delivered), delivered
    assert (project / "export.py").exists() and (project / "check.py").read_text() == CHECK
    assert report["completed"], (detail["state"], detail.get("error"))
    final = hub.get(detail["current_id"], settings)
    assert final["validation"] == "passed" and "PASS 210 30 export" in final["validation_tail"], final.get("validation_tail")
    verdict = hub._status(settings.home / "tasks" / detail["review_id"])
    assert verdict.get("verdict_value") == "pass" and not verdict.get("review_stale"), verdict
    assert not intervention.inbox(settings)
    evidence = {
        "label": label, "main": main, "rounds": [a["task_id"] for a in leads], "review": detail["review_id"],
        "workers": {name: [(t, s["status"], m.get("retry_of")) for t, m, s in runs] for name, runs in by_metric.items()},
        "max_overlap": overlap, "max_running": settings.max_running, "decision": decisions[0]["decision_id"],
        "changes": [c.get("id") or c.get("change_id") for c in delivered], "validation": final["validation_tail"].strip(),
    }
    (project.parent / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print("PASS", json.dumps(evidence, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="B4")
    parser.add_argument("--verify", type=Path, help="复核之前的测试目录，不调用任何 CLI")
    parser.add_argument("--resume", type=Path, help="在之前的测试目录上由用户续跑主控（被阻断后修正再续跑）")
    args = parser.parse_args()
    if args.resume:
        import os
        base = args.resume.resolve(strict=True)
        os.environ["AGENT_HUB_HOME"] = str(base / "hub")
        settings = config.load_settings()
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        current = main_detail.find(settings, main)["current_id"]
        reply = hub.continue_task(current, RESUME, 3600, settings)
        print("continued", reply["task_id"], flush=True)
        monitor(settings, main, answered=True, interrupted=True,
                changed=bool(changes.list_changes(main, settings)))
        verify(settings, base / "project", main, args.label)
    elif args.verify:
        base = args.verify.resolve(strict=True)
        settings = replace(config.load_settings(), home=base / "hub")
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        verify(settings, base / "project", main, args.label)
    else:
        run(args.label)
