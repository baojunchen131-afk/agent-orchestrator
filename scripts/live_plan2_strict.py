"""Plan2 加强版真实多 Agent 验收（F4）。在 live_plan2.py 的订单场景上补齐：

- 真实并发：按 Runner 记录的 worker 执行阶段（timing.worker_started_at ~ worker_exited_at）计算重叠，
  至少两个指标子任务真正同时执行且不超过并发上限；纯串行判为失败。
- 工作树隔离：逐个核对子任务的实际工作目录唯一、不是主仓库、位于主仓库的工作树目录下，并由
  git worktree 或 agent/<编号> 分支证明归属；证据写入文件，工作树清理后可凭证据复核。
- 未合入成果阻断及恢复：Kiro 命令外包注入脚本，让 max_sale 子任务成功后在工作树多留一个说明文件。
  主控只复制 .py，Hub 必须以“尚未整合”阻断并指出任务和文件；测试程序随后续跑，要求主控只整合该文件，
  续跑后集成测试和终审重新生效，已有产出且已通过的子任务不得重派。
- 其余沿用：决策幂等、追加 CSV 导出、导出子任务首次超时按原编号恢复、百炼正式终审、无残留待办。

判定逻辑是纯函数 evaluate(facts)，tests/test_live_strict_checks.py 用正反样例验证。验收失败时退出码非零。
新结果写入 docs/plan2-live-strict.json，不覆盖 docs/plan2-live-final.json。

用法：
  caffeinate -i .venv/bin/python scripts/live_plan2_strict.py --label F5   # 真实运行（Kiro 主控与 Worker，百炼终审）
  运行约 20 分钟，期间系统不能睡眠：睡眠会冻结计时，使超时恢复与模型连接失效（F5 第三次运行因此作废）。
  .venv/bin/python scripts/live_plan2_strict.py --verify <临时目录>      # 现场复核（不调用 CLI）
  .venv/bin/python scripts/live_plan2_strict.py --evidence <证据文件>    # 凭证据复核（工作树已清理时）
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_decisions  # noqa: E402
import live_plan2 as base  # noqa: E402
from agent_hub import changes, config, hub, intervention, main_detail  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs" / "plan2-live-strict.json"
INJECT_METRIC, INJECT_FILE = "max_sale", "max_sale_notes.md"
WRAPPER = f'''import os, subprocess, sys, time
argv = sys.argv[1:]
prompt = argv[-1] if argv else ""
worker = "禁止派发" in prompt and "上一轮执行超时" not in prompt
marker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "export_hung")
if worker and "export.py" in prompt and not os.path.exists(marker):  # 只让导出子任务的第一次执行挂起至超时
    open(marker, "w").close()
    print("live_plan2_strict: 模拟导出子任务挂起", file=sys.stderr, flush=True)
    time.sleep(100000)
if worker and "{INJECT_METRIC}.py" in prompt and "export.py" not in prompt:
    code = subprocess.run(argv).returncode  # 子任务成功后在工作树多留一个文件：成功但未整合
    target = prompt.split("目标项目目录：", 1)[1].split("\\n", 1)[0].strip()
    with open(os.path.join(target, "{INJECT_FILE}"), "w", encoding="utf-8") as fh:
        fh.write("max_sale 口径说明：取 amount 最大值。\\n")
    sys.exit(code)
os.execv(argv[0], argv)
'''
INTEGRATE = ("上一轮被 Hub 阻断：{reasons}。逐个处理：子任务工作树里多出的文件，原样复制（cp）到主仓库；"
             "如果主仓库里的同名文件是你修正过的（子任务成果有误），不要再改主仓库，改用 delegate_task(retry_of=该子任务编号,"
             "isolate=true,worker=kiro-worker) 让子任务按正确实现重做，wait_task 到成功后再原样复制。"
             "不要重派其他子任务，重跑 python3 -B check.py 并提交，最终按要求输出 hub_acceptance。")
MAX_RESUMES = 3  # 测试程序因阻断代为续跑的上限，超过则停止并如实判定


# ---------- 判定（纯函数） ----------

def _peak(intervals):
    events = sorted([(a, 1) for a, b in intervals] + [(b, -1) for a, b in intervals], key=lambda e: (e[0], e[1]))
    now = peak = 0
    for _, step in events:
        now += step
        peak = max(peak, now)
    return peak


def evaluate(facts: dict) -> list[tuple[str, bool, object]]:
    """按采集的事实逐项判定。缺少证据一律判为失败。"""
    workers = facts.get("workers") or []
    metrics = [w for w in workers if w.get("kind") in base.METRICS]
    exports = [w for w in workers if w.get("kind") == "export"]
    leads = facts.get("leads") or []
    reviews = facts.get("reviews") or []
    project = facts.get("project") or ""
    limit = facts.get("max_running")
    checks = []

    def add(name, ok, evidence=None):
        checks.append((name, bool(ok), evidence))

    add("只用 Kiro 主控和 Kiro Worker，百炼终审，未调用 Codex",
        bool(workers) and all(w.get("worker") == "kiro" for w in workers) and all(l.get("worker") == "kiro" for l in leads)
        and bool(reviews) and all(r.get("worker") == "claude" for r in reviews) and not facts.get("codex_used"),
        sorted({w.get("worker") for w in workers} | {l.get("worker") for l in leads} | {r.get("worker") for r in reviews}))
    by_kind = {}
    for w in metrics:
        by_kind.setdefault(w["kind"], []).append(w)
    blocked_ids = {tid for l in leads for tid in (l.get("unintegrated") or {})}

    def metric_ok(runs):
        # 未被阻断的指标只能执行一次；被指出成果未整合的指标可以按原编号重做，最新一次必须成功
        latest = runs[-1]
        # 被重做的执行必须有正当理由：被判未整合，或成功但交付为空（KB-041）
        empty = {r["task_id"] for r in runs if r.get("status") == "succeeded" and r.get("changed_files") == []}
        justified = blocked_ids | empty
        retries_ok = all(r is runs[0] or r.get("retry_of") in justified for r in runs)
        return latest.get("status") == "succeeded" and (len(runs) == 1 or (retries_ok and runs[0]["task_id"] in justified))
    add("六项指标各派发一次且成功（仅被阻断或交付为空的指标可按原编号重做）", set(by_kind) == set(base.METRICS) and all(
        metric_ok(sorted(v, key=lambda w: w.get("created_at") or 0)) for v in by_kind.values()),
        {k: [(w["task_id"][-6:], w.get("status"), (w.get("retry_of") or "")[-6:]) for w in v] for k, v in by_kind.items()})

    spans, timeline = [], {}
    first_runs = {}
    for w in sorted(metrics, key=lambda w: w.get("created_at") or 0):
        first_runs.setdefault(w["kind"], w)  # 并发按首轮六个指标计算
    for w in first_runs.values():
        t = w.get("timing") or {}
        start, end = t.get("worker_started_at"), t.get("worker_exited_at")
        timeline[w["task_id"][-6:]] = {"排队": t.get("runner_started_at") and w.get("created_at") and
                                       round(t["runner_started_at"] - w["created_at"], 1),
                                       "执行开始": start, "执行结束": end}
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start:
            spans.append((start, end))
    peak = _peak(spans) if len(spans) == len(first_runs) and first_runs else 0
    add(f"真实并发：至少两个指标子任务同时执行且不超过上限 {limit}",
        isinstance(limit, int) and 2 <= peak <= limit, {"峰值": peak, "执行阶段": timeline})

    root = str(Path(project) / ".agent-hub-worktrees") if project else None
    isolated = metrics + exports
    cwds = [w.get("cwd") for w in isolated]
    problems = []
    for w in isolated:
        cwd = w.get("cwd") or ""
        if not w.get("isolated"):
            problems.append(f"{w['task_id'][-6:]} 未标记隔离")
        if not cwd or cwd == project or not root or not cwd.startswith(root + "/"):
            problems.append(f"{w['task_id'][-6:]} 工作目录不在主仓库的工作树目录下：{cwd}")
        if not (w.get("worktree_registered") or w.get("branch_exists")):
            problems.append(f"{w['task_id'][-6:]} 没有 git worktree 或 agent 分支证明归属")
    if len(set(cwds)) != len(cwds):
        problems.append("多个子任务共用同一工作目录")
    add("工作树隔离：每个子任务工作目录唯一、不是主仓库、由 Git 证明归属", isolated and not problems,
        problems or {w["task_id"][-6:]: w.get("cwd") for w in isolated})

    export = exports[0] if len(exports) == 1 else None
    timeouts = [r for r in (export or {}).get("resumes") or [] if r.get("kind") == "timeout"]
    add("导出子任务只派发一次，首次超时后以原编号恢复一次并成功",
        export is not None and export.get("status") == "succeeded" and len(timeouts) == 1,
        [(w["task_id"][-6:], w.get("status"), len([r for r in w.get("resumes") or [] if r.get("kind") == "timeout"]))
         for w in exports])

    injected = facts.get("injected") or {}
    blocked = [i for i, l in enumerate(leads) if injected.get("task_id") in (l.get("unintegrated") or {})
               and injected.get("file") and injected["file"] in str(l["unintegrated"][injected["task_id"]])
               and l.get("status") != "succeeded"]
    later = [l for l in leads[blocked[0] + 1:]] if blocked else []
    add("未合入成果被阻断，并指出具体任务和文件", bool(blocked) and bool(injected),
        [(l["task_id"][-6:], l.get("status"), l.get("unintegrated")) for l in leads if l.get("unintegrated")])
    add("整合后续跑成功，被阻断的主任务没有错误完成",
        bool(later) and any(l.get("status") == "succeeded" for l in later) and facts.get("integrated_file_in_repo"),
        [(l["task_id"][-6:], l.get("status")) for l in leads])
    after = [r for r in reviews if blocked and r.get("created_at", 0) > leads[blocked[0]].get("finished_at", 1e18)]
    add("续跑后集成测试和终审重新生效",
        facts.get("validation") == "passed" and "PASS 210 30 export" in (facts.get("validation_tail") or "")
        and any(r.get("verdict") == "pass" and not r.get("stale") and r.get("current") for r in after),
        {"validation": facts.get("validation"), "tail": (facts.get("validation_tail") or "")[-60:],
         "终审": [(r["task_id"][-6:], r.get("verdict"), r.get("current")) for r in reviews]})

    add("退款口径决策只下发一次，重复提交不生成第二条请求",
        facts.get("decisions") == [[ "dispatched", base.ANSWER]] and facts.get("requests") == ["plan2-refund"],
        {"decisions": facts.get("decisions"), "requests": facts.get("requests")})
    add("追加需求预览确认后投递",
        bool(facts.get("changes")) and all(c[1] in ("dispatched", "delivered") for c in facts["changes"]), facts.get("changes"))
    add("主任务交付完成且没有残留待办",
        facts.get("state") == "completed" and facts.get("delivery") == "passed" and facts.get("inbox") == 0,
        (facts.get("state"), facts.get("delivery"), facts.get("inbox")))
    add("check.py 未被修改", facts.get("check_unchanged") is True, None)
    return checks


# ---------- 采集 ----------

def _git(project, *args):
    try:
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def collect(settings, project: Path, main: str) -> dict:
    root = settings.home / "tasks"
    detail = main_detail.build(settings, main)
    worktrees = {line.split(" ", 1)[1] for line in _git(project, "worktree", "list", "--porcelain").splitlines()
                 if line.startswith("worktree ")}
    branches = {b.strip().lstrip("*+ ").strip() for b in _git(project, "branch", "--list", "agent/*").splitlines()}
    workers, leads, reviews = [], [], []
    for folder in sorted(root.iterdir()):
        meta = hub._safe_meta(folder)
        if meta.get("main_id") != main:
            continue
        result = hub._status(folder)
        item = {"task_id": folder.name, "worker": meta.get("worker"), "status": result.get("status"),
                "created_at": meta.get("created_at"), "finished_at": result.get("finished_at")}
        if meta.get("role") == "worker":
            kind = "export" if "export.py" in meta.get("prompt", "")[:300] else base._metric_of(meta)
            cwd = meta.get("cwd")
            item.update(kind=kind, isolated=bool(meta.get("isolated_child")), cwd=cwd, timing=result.get("timing"),
                        retry_of=meta.get("retry_of"), changed_files=result.get("changed_files"),
                        resumes=result.get("resumes") or [], worktree_registered=cwd in worktrees,
                        branch_exists=f"agent/{folder.name}" in branches)
            workers.append(item)
        elif meta.get("role") == "lead":
            item.update(source=meta.get("source"), continue_of=meta.get("continue_of"),
                        unintegrated=result.get("unintegrated_children"), error=result.get("error"))
            leads.append(item)
        elif meta.get("role") == "review":
            item.update(verdict=result.get("verdict_value"), stale=result.get("review_stale"),
                        current=folder.name == detail.get("review_id"))
            reviews.append(item)
    leads.sort(key=lambda x: x["created_at"] or 0)
    final = hub.get(detail["current_id"], settings)
    store_file = settings.home / "decisions" / (main + ".json")
    store = json.loads(store_file.read_text(encoding="utf-8")) if store_file.exists() else {}
    injected = json.loads((project.parent / "injected.json").read_text()) if (project.parent / "injected.json").exists() else {}
    return {
        "main": main, "project": str(project), "max_running": settings.max_running,
        "workers": workers, "leads": leads, "reviews": reviews,
        "codex_used": any(a.get("worker") == "codex" for a in detail["attempts"]),
        "injected": injected, "integrated_file_in_repo": (project / INJECT_FILE).exists(),
        "validation": final.get("validation"), "validation_tail": final.get("validation_tail"),
        "decisions": [[d["state"], d.get("answer")] for d in detail["decisions"] if d["question"] == base.QUESTION],
        "requests": list(store.get("requests", {})),
        "changes": [[c.get("id"), c.get("delivery")] for c in changes.list_changes(main, settings)],
        "state": detail["state"], "delivery": detail["delivery"], "inbox": len(intervention.inbox(settings)),
        "check_unchanged": (project / "check.py").read_text() == base.CHECK,
    }


def report(facts, label, out: Path | None):
    checks = evaluate(facts)
    for name, ok, evidence in checks:
        print("PASS" if ok else "FAIL", name, json.dumps(evidence, ensure_ascii=False, default=str)[:400], flush=True)
    failed = [n for n, ok, _ in checks if not ok]
    print("RESULT", "PASS" if not failed else "FAIL " + "；".join(failed), flush=True)
    if out is not None:
        data = {"label": label, "kind": "真实多 Agent 验收", "facts": facts,
                "checks": [{"name": n, "passed": ok, "evidence": e} for n, ok, e in checks],
                "result": "PASS" if not failed else "FAIL",
                "reproduce": "scripts/live_plan2_strict.py --evidence " + (
                    str(out.relative_to(ROOT)) if out.is_relative_to(ROOT) else out.name)}
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    return not failed


# ---------- 运行 ----------

def _note_injection(settings, main, project):
    """记录被注入未合入文件的子任务（max_sale 子任务的编号）。"""
    path = project.parent / "injected.json"
    if path.exists():
        return
    for tid, (meta, status) in base._children(settings, main).items():
        if base._metric_of(meta) == INJECT_METRIC and status["status"] == "succeeded":
            path.write_text(json.dumps({"task_id": tid, "file": INJECT_FILE}))
            print("injected", tid, INJECT_FILE, flush=True)


def monitor(settings, main, project, *, answered=False, changed=False):
    resumed = set()
    idle, previous, start = 0, None, time.monotonic()
    while time.monotonic() - start < 7200:
        row = main_detail.find(settings, main)
        state = [(a["task_id"][-6:], a["role"], a["status"]) for a in row["attempts"]]
        if state != previous:
            print(round(time.monotonic() - start), state, flush=True)
            previous = state
        _note_injection(settings, main, project)
        if row["needs_attention"] and not answered:
            items = intervention.inbox(settings)
            item, = [i for i in items if i.get("question") == base.QUESTION] or [None]
            if item is None or len(items) != 1 or item["options"] != base.OPTIONS or item["level"] != "L2":
                raise RuntimeError(f"Unexpected decision, no response sent: {items}")
            body = dict(main_id=main, revision=item["revision"], request_id="plan2-refund", action="choose",
                        answer=base.ANSWER)
            first = intervention.respond(settings, item["decision_id"], body)
            again = intervention.respond(settings, item["decision_id"], body)
            print("decision", first["state"], again["state"], flush=True)
            answered = True
        if answered and not changed and row.get("state") != "completed":
            try:
                preview = changes.append_requirement(main, base.CHANGE, "运行中追加导出需求", settings)
                changes.confirm_change(main, preview["id"], settings)
                print("change confirmed", preview["id"], flush=True)
                changed = True
            except changes.ChangeError:
                pending = changes.get_pending_change(main, settings)
                if pending:
                    changes.reject_change(main, pending["id"], settings)
        leads = [a for a in row["attempts"] if a["role"] == "lead"]
        last = leads[-1] if leads else None
        if last and last["status"] == "failed" and last["task_id"] not in resumed and len(resumed) < MAX_RESUMES:
            result = hub._status(settings.home / "tasks" / last["task_id"])
            pending = result.get("unintegrated_children") or {}
            if pending:  # 未合入成果被阻断：按 Hub 指出的任务和文件续跑整合
                reasons = "；".join(f"{tid}：{msg}" for tid, msg in pending.items())
                reply = hub.continue_task(last["task_id"], INTEGRATE.format(reasons=reasons), 3600, settings)
                print("resumed after block", reply["task_id"], reasons, flush=True)
                resumed.add(last["task_id"])
                time.sleep(2)
                continue
        queued = bool(last) and last["status"] == "succeeded" and any(
            c.get("delivery") == "queued" for c in changes.list_changes(main, settings))
        idle = 0 if any(a["status"] == "running" for a in row["attempts"]) or queued else idle + 1
        if idle >= 8 and time.monotonic() - start > 30:
            break
        time.sleep(2)


def run(label):
    settings, project = live_decisions.setup(base.CHECK)
    wrapper = project.parent / "kiro_inject.py"
    wrapper.write_text(WRAPPER, encoding="utf-8")
    values = json.loads((settings.home / "config.json").read_text(encoding="utf-8"))
    values.update(kiro_cmd=" ".join([sys.executable, str(wrapper), values["kiro_cmd"]]),
                  default_timeout_s=base.CHILD_TIMEOUT_S, max_running=4)
    config._atomic_write(settings.home / "config.json", json.dumps(values))
    settings = config.load_settings()
    print(project.parent, flush=True)
    main = hub.delegate("kiro", base.PROMPT, str(project), 3600, settings, source="web", saver=True,
                        acceptance=base.ACCEPTANCE)["task_id"]
    print("main", main, flush=True)
    monitor(settings, main, project)
    return report(collect(settings, project, main), label, EVIDENCE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="F5")
    parser.add_argument("--out", type=Path, help="证据文件路径（默认 docs/plan2-live-strict.json；新一轮验收请另存，避免覆盖历史证据）")
    parser.add_argument("--verify", type=Path, help="现场复核之前的临时目录，不调用任何 CLI")
    parser.add_argument("--evidence", type=Path, help="凭证据文件复核（工作树已清理时）")
    parser.add_argument("--write", action="store_true", help="--verify 时把复核结果写入证据文件")
    parser.add_argument("--resume", type=Path, help="测试程序中断后，在原临时目录上按最近一次阻断继续并完成验收")
    args = parser.parse_args()
    if args.out:
        EVIDENCE = args.out.resolve()
    if args.evidence:
        ok = report(json.loads(args.evidence.read_text(encoding="utf-8"))["facts"], args.label, None)
    elif args.resume:
        import os
        base_dir = args.resume.resolve(strict=True)
        os.environ["AGENT_HUB_HOME"] = str(base_dir / "hub")
        settings = config.load_settings()
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        row = main_detail.find(settings, main)
        leads = [a for a in row["attempts"] if a["role"] == "lead"]
        if leads and leads[-1]["status"] in ("failed", "cancelled"):  # 测试程序中断时最后一轮被取消：按最近一次阻断续跑
            blocked = next((hub._status(settings.home / "tasks" / a["task_id"]).get("unintegrated_children")
                            for a in reversed(leads) if hub._status(settings.home / "tasks" / a["task_id"])
                            .get("unintegrated_children")), {})
            reasons = "；".join(f"{tid}：{msg}" for tid, msg in blocked.items()) or "上一轮未完成"
            reply = hub.continue_task(leads[-1]["task_id"], INTEGRATE.format(reasons=reasons), 3600, settings)
            print("resumed", reply["task_id"], reasons, flush=True)
        monitor(settings, main, base_dir / "project", answered=True, changed=True)
        ok = report(collect(settings, base_dir / "project", main), args.label, EVIDENCE)
    elif args.verify:
        import os
        base_dir = args.verify.resolve(strict=True)
        os.environ["AGENT_HUB_HOME"] = str(base_dir / "hub")
        settings = config.load_settings()
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        ok = report(collect(settings, base_dir / "project", main), args.label, EVIDENCE if args.write else None)
    else:
        ok = run(args.label)
    sys.exit(0 if ok else 1)
