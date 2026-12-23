"""Plan2 阶段性真实验收（极致省额：Kiro 主控与 Kiro Worker，claude-bailian 经 Hub 正式审查链路终审，不调用 Codex）。

场景（plan2.md 第 5 节）：
1. 主控用 schedule_tasks 一次提交六个独立节点，每个由 Kiro Worker 在独立工作树实现一项订单指标。记录实际并发重叠。
2. 主控提出退款口径的 L2 决策。测试程序答复“只统计销售额，退款单列”，并用同一请求编号重复提交，验证只下发一次。
3. 运行中追加 CSV 导出需求，预览后确认，由下一轮续接交付。
4. 只让导出子任务超时一次：Kiro 命令外包一层注入脚本，导出子任务首次执行挂起直到超时，Hub 以原任务编号
   自动恢复，第二次执行放行真实 CLI。六项已通过的指标不重派。
5. 集成测试 check.py、百炼终审通过，交付报告记录执行编号、重试关系、人工介入和终审结论。

未合入差异的阻断由离线用例覆盖（test_integration_stage、test_finish、test_integration_cache），本脚本不注入。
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
CHILD_TIMEOUT_S = 300  # 子任务默认超时；指标子任务约一分钟完成，导出子任务首次执行在此超时
WRAPPER = """import os, sys, time
argv = sys.argv[1:]
prompt = argv[-1] if argv else ""
# 只拦截导出子任务的首次执行：执行者提示含“禁止派发”，超时恢复会在提示前加“上一轮执行超时”
if "禁止派发" in prompt and "export.py" in prompt and "上一轮执行超时" not in prompt:
    print("live_plan2: 模拟导出子任务挂起", file=sys.stderr, flush=True)
    time.sleep(100000)
os.execv(argv[0], argv)
"""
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
PROMPT = f"""订单报表真实验收。只在目标项目内工作，不改 check.py。子任务不提交；每轮验收通过后由你 git add 并 git commit（中文提交说明），保持仓库干净，后续轮次才能创建独立工作树。严格执行下列流程：
1. 首先一次调用 schedule_tasks(tasks=[...],wait_s=2) 传六个独立节点 {NODES}，每个必须 isolate=true,worker=kiro-worker。每项 prompt 要求仅在分配的工作树写同名 .py 定义 metric(rows)，严格按 check.py 注释中同名字段计算，空列表返回 0，不提交，不写其他文件，简短回复。不要用其他方式代写。
2. 立即调用 decision_exchange(questions=[{{level:"L2",action:"user",question:"{QUESTION}",evidence:"check.py 仅定义基础指标，业务展示口径待确认",tried:"核对基础指标",impact:"收入展示",options:{json.dumps(OPTIONS, ensure_ascii=False)},recommendation:"{ANSWER}",reason:"需业务方确认",blocking:true,unit_ids:[]}}])。请等待用户决策。继续空参 schedule_tasks 直到 done，再用 decision_exchange 查询并 ack_batch 确认，勿重派成功项。
3. 将六个成功子任务的 .py 文件从各自 cwd 原样复制到主仓库。若进入追加需求轮次，导出功能也必须派一个 kiro-worker（isolate=true）在工作树实现 export.py，不要自己代写，等待它完成（可能需要数分钟），复制后再验收。按用户答复编写 report.py 的 summary(rows)，返回包含六项指标的字典，并在文件开头注释口径说明，运行 python3 -B check.py。若进入后续追加轮次只做增量，不再重新派发或提问。最终按要求输出独占一行 hub_acceptance 后换行 JSON items。"""
RESUME = ("上一轮被 Hub 阻断。请先核对阻断原因（未成功或未整合的必需子任务、验收失败），按原隔离方式用 retry_of 重派"
          "需要恢复的子任务，不要代写，也不要重派已成功的子任务。合入后重跑 python3 -B check.py，最终按要求输出 hub_acceptance。")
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
    wrapper = project.parent / "kiro_timeout_once.py"
    wrapper.write_text(WRAPPER, encoding="utf-8")
    values = json.loads((settings.home / "config.json").read_text(encoding="utf-8"))
    values.update(kiro_cmd=" ".join([sys.executable, str(wrapper), values["kiro_cmd"]]),
                  default_timeout_s=CHILD_TIMEOUT_S, max_running=4)
    config._atomic_write(settings.home / "config.json", json.dumps(values))
    settings = config.load_settings()
    print(project.parent, flush=True)
    main = hub.delegate("kiro", PROMPT, str(project), 3600, settings, source="web", saver=True,
                        acceptance=ACCEPTANCE)["task_id"]
    print("main", main, flush=True)
    monitor(settings, main)
    verify(settings, project, main, label)


def monitor(settings, main, *, answered=False, changed=False):
    """观察主任务直到结束：答复决策、运行中追加需求。"""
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
    """只读复核真实执行结果。逐项给出结论和证据，全部通过才算通过。"""
    detail = main_detail.build(settings, main)
    attempts = detail["attempts"]
    leads = [a for a in attempts if a["role"] == "lead"]
    reviews = [a for a in attempts if a["role"] == "review"]
    workers = _children(settings, main)
    by_metric, exports = {}, []
    for tid, (meta, status) in workers.items():
        if "export.py" in meta.get("prompt", "")[:300]:
            exports.append((tid, meta, status))
        else:
            by_metric.setdefault(_metric_of(meta), []).append((tid, meta, status))
    spans = sorted((m["created_at"], s.get("finished_at") or time.time()) for m, s in workers.values())
    overlap = max((sum(1 for a, b in spans if a <= t < b) for t, _ in spans), default=0)
    decisions = [d for d in detail["decisions"] if d["question"] == QUESTION]
    store_file = settings.home / "decisions" / (main + ".json")
    store = json.loads(store_file.read_text(encoding="utf-8")) if store_file.exists() else {}
    delivered = changes.list_changes(main, settings)
    final = hub.get(detail["current_id"], settings)
    verdict = hub._status(settings.home / "tasks" / detail["review_id"]) if detail.get("review_id") else {}
    export = exports[0] if len(exports) == 1 else None
    timeouts = [r for r in (export[2].get("resumes") or []) if r.get("kind") == "timeout"] if export else []
    checks = [
        ("只用 Kiro 主控和 Kiro Worker，未调用 Codex",
         all(m["worker"] == "kiro" for m, _ in workers.values()) and not any(a["worker"] == "codex" for a in attempts),
         sorted({a["worker"] for a in attempts})),
        ("六项指标各派发一次、成功且使用独立工作树",
         set(by_metric) == set(METRICS) and all(len(r) == 1 and r[0][2]["status"] == "succeeded" and r[0][1].get("isolated_child")
                                                for r in by_metric.values()),
         {n: [(t[-6:], s["status"], bool(m.get("isolated_child"))) for t, m, s in r] for n, r in by_metric.items()}),
        (f"并发不超过上限 {settings.max_running}", 0 < overlap <= settings.max_running, overlap),
        ("退款口径决策只下发一次，重复提交不生成第二条请求",
         len(decisions) == 1 and decisions[0]["answer"] == ANSWER and decisions[0]["state"] == "dispatched"
         and list(store.get("requests", {})) == ["plan2-refund"], [(d["state"], d.get("answer")) for d in decisions]),
        ("追加需求预览确认后投递", bool(delivered) and all(c.get("delivery") in ("dispatched", "delivered") for c in delivered),
         [(c.get("id"), c.get("delivery")) for c in delivered]),
        ("导出子任务只派发一次，超时一次后以原编号恢复成功",
         export is not None and export[2]["status"] == "succeeded" and len(timeouts) == 1,
         [(t[-6:], s["status"], len([r for r in s.get("resumes") or [] if r.get("kind") == "timeout"])) for t, _, s in exports]),
        ("导出子任务的原执行与恢复使用独立工作树", export is not None and bool(export[1].get("isolated_child")),
         export and export[1].get("isolated_child")),
        ("集成测试通过且包含导出", final.get("validation") == "passed" and "PASS 210 30 export" in (final.get("validation_tail") or ""),
         (final.get("validation"), (final.get("validation_tail") or "").strip()[-80:])),
        ("百炼经 Hub 正式审查链路终审通过且未过期",
         bool(reviews) and all(a["worker"] == "claude" for a in reviews) and verdict.get("verdict_value") == "pass"
         and not verdict.get("review_stale"), (detail.get("review_id"), verdict.get("verdict_value"))),
        ("主任务交付完成且没有残留待办", detail["report"]["completed"] and not intervention.inbox(settings),
         (detail["state"], detail["delivery"])),
        ("check.py 未被修改", (project / "check.py").read_text() == CHECK, None),
    ]
    evidence = {"label": label, "main": main, "rounds": [(a["task_id"], a["status"]) for a in leads],
                "reviews": [(a["task_id"], a["status"]) for a in reviews], "max_overlap": overlap,
                "checks": [{"name": n, "passed": bool(ok), "evidence": e} for n, ok, e in checks]}
    (project.parent / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str))
    for n, ok, e in checks:
        print("PASS" if ok else "FAIL", n, json.dumps(e, ensure_ascii=False, default=str)[:300], flush=True)
    failed = [n for n, ok, _ in checks if not ok]
    print("RESULT", "PASS" if not failed else "FAIL " + "；".join(failed), flush=True)
    return not failed

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="B4")
    parser.add_argument("--verify", type=Path, help="复核之前的测试目录，不调用任何 CLI")
    parser.add_argument("--resume", type=Path, help="在之前的测试目录上由用户续跑主控（被阻断后修正再续跑）")
    args = parser.parse_args()
    if args.resume:
        import os
        base = args.resume.resolve(strict=True)
        if not (base / "hub" / "config.json").is_file() or not (base / "project" / "check.py").is_file():
            raise SystemExit("不是 live_plan2 生成的临时目录，拒绝续跑")  # 防止回落到用户的真实配置
        os.environ["AGENT_HUB_HOME"] = str(base / "hub")
        settings = config.load_settings()
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        current = main_detail.find(settings, main)["current_id"]
        reply = hub.continue_task(current, RESUME, 3600, settings)
        print("continued", reply["task_id"], flush=True)
        monitor(settings, main, answered=True, changed=bool(changes.list_changes(main, settings)))
        verify(settings, base / "project", main, args.label)
    elif args.verify:
        base = args.verify.resolve(strict=True)
        settings = replace(config.load_settings(), home=base / "hub")
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        verify(settings, base / "project", main, args.label)
    else:
        run(args.label)
