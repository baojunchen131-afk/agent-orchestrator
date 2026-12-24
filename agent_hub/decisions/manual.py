"""主控停写、人工保留工作区和归还。目录占用和派发复用 Hub 锁。"""
import json
import secrets
from pathlib import Path

from .. import config, hub, integration, intervention, main_detail, review, routing, runner_guard
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository


def _path(settings, main):
    if not repository.TASK_ID_RE.fullmatch(main):
        raise hub.HubError("主任务编号无效")
    return settings.home / "manual" / (main + ".json")


def _read(path):
    return json.loads(path.read_text()) if path.exists() else None


def _save(path, value):
    path.parent.mkdir(exist_ok=True)
    config._atomic_write(path, json.dumps(value, ensure_ascii=False))


def check(settings, cwd, root, info):
    """新写入者只能凭同一主控的有效归还预览占用该目录。"""
    ticket = (info or {}).get("return_ticket")
    matched = None
    for path in (settings.home / "manual").glob("*.json"):
        record = _read(path)
        if not record:
            continue
        other = Path(record["cwd"])
        if not (cwd.is_relative_to(other) or other.is_relative_to(cwd) or
                (root and str(root) == record["root"])):
            continue
        if not ticket or record.get("ticket") != ticket or info["task_id"] != record["owner"] or other != cwd:
            raise hub.HubError("人工接管中，归还前禁止写入此工作区")
        digest = review.collect_changes(cwd, record["base"])["digest"]
        if digest != record["digest"] or integration.branch_of(cwd) != record["branch"] or review.current_commit(cwd) != record["head"]:
            raise hub.HubError("预览后工作区有变动，请重新预览")
        matched = path
    if ticket and not matched:
        raise hub.HubError("归还预览已失效")
    return matched


def _current(s, main, owner):
    row = main_detail.find(s, main)
    if row.get("current_id") != owner or row.get("needs_attention"):
        raise hub.HubError("主控已变更或有未处理决策，请刷新")
    meta = query.read_meta(hub.task_path(owner, s))
    if not routing.lead(meta) or not meta.get("git_root") or not meta.get("git_base"):
        raise hub.HubError("仅支持具有 Git 基线的主控任务")
    return row, meta


def acquire(s, main, owner):
    path = _path(s, main)
    row, meta = _current(s, main, owner)
    cwd = hub.resolve_cwd(meta["cwd"], s)
    if _read(path):
        raise hub.HubError("该任务已接管")
    if any(a["status"] == "running" and a["role"] == "review" for a in row["attempts"]):
        raise hub.HubError("终审进行中，请等待结束")
    if query.status(hub.task_path(owner,s))["status"] == "running":
        hub.cancel(owner, s)
    with hub._lock(s):
        row, meta = _current(s, main, owner)
        check(s, cwd, meta["git_root"], None)
        for folder in (s.home/"tasks").iterdir():
            if not repository.TASK_ID_RE.fullmatch(folder.name):
                continue
            m = ownership.safe_meta(folder)
            if not m.get("cwd"):
                continue
            work = Path(m["cwd"])
            related = folder.name == owner or m.get("parent_id") == owner or m.get("main_id") == main
            if not related and not (m.get("git_root") == meta["git_root"] or
                                     work.is_relative_to(cwd) or cwd.is_relative_to(work)):
                continue
            state = query.status(folder)["status"]
            if state == "running":
                raise hub.HubError("尚有执行或审查未退出，请稍后重试")
            if state == "lost" or folder.name == owner or m.get("parent_id") == owner:
                runner_guard.ensure_released(folder)
        base = review.baseline(cwd)
        if not base or base["root"] != meta["git_base"]["root"]:
            raise hub.HubError("仓库归属已变化")
        _save(path, dict(owner=owner, cwd=str(cwd), root=meta["git_root"], base=base))
    return {"held": True}


def action(s, main, body):
    path = _path(s, main)
    op, owner = body.get("action"), body.get("owner")
    if op == "take" and body.get("confirm") is True:
        return acquire(s, main, owner)
    with hub._lock(s):
        rec = _read(path)
        if not rec or rec["owner"] != owner:
            raise hub.HubError("接管记录已失效")
        if op == "release" and body.get("confirm") is True:
            path.unlink()
            return {"held": False}
        row, meta = _current(s, main, owner)
        cwd = hub.resolve_cwd(rec["cwd"], s)
        if op == "preview":
            changes = review.collect_changes(cwd, rec["base"])
            rec.update(digest=changes["digest"], ticket=secrets.token_urlsafe(24),
                       branch=integration.branch_of(cwd), head=review.current_commit(cwd))
            _save(path, rec)
            return {"files": changes["files"], "ticket": rec["ticket"], "branch": rec["branch"]}
        if op != "return" or body.get("confirm") is not True or not rec.get("ticket") or body.get("ticket") != rec["ticket"]:
            raise hub.HubError("归还需先预览并确认")
        if rec["branch"] != meta.get("integration_branch"):
            raise hub.HubError("请先切回原分支")
    worker = body.get("worker") or meta["worker"]
    if worker not in ("kiro","claude","codex") or (meta.get("saver") and worker != "kiro"):
        raise hub.HubError("该模式不允许切换到此主控")
    if not routing.available(getattr(s, worker+"_cmd")):
        raise hub.HubError("所选主控不可用")
    if meta.get("recovery") is not None or (s.home/"tasks"/owner/"live-decisions.json").exists():
        from .. import live_decisions
        if meta.get("recovery") is not None or live_decisions.pending(s.home/"tasks"/owner):
            raise hub.HubError("需先处理原主控的恢复限制或人工审批，请解除占用并从原会话继续")
    decisions, _ = intervention.view(row, s)
    answers = [(i.get("question"),i.get("answer")) for i in decisions if i.get("state")=="dispatched"]
    history = [(u["task_id"],u.get("status")) for u in row.get("units",[])]
    original = hub._review_requirement(s, meta)
    work = (original + "\n人工归还。先检查用户改动，保留修改，执行回归测试。历史决定不替代新审批。"
            + "\n已投递答复：" + json.dumps(answers,ensure_ascii=False)
            + "\n子任务及状态（失败的按 retry_of 恢复）：" + json.dumps(history)
            + "\n计划：" + (main_detail.build(s,main)["plan"] or {}).get("markdown","")[:5000])
    prior = {k:meta.get(k) for k in ("agent_root","project","git_base","planner","planner_id","acceptance_history","fix_round")}
    prior.update(task_id=owner, return_ticket=rec["ticket"], original_prompt=original)
    reviewer = meta.get("reviewer","auto")
    if worker == reviewer:
        raise hub.HubError("新主控与指定裁判冲突，请选择其他主控")
    return hub.delegate(worker if worker=="kiro" else worker+"-lead", work, str(cwd), None,s,source="web",
                        continue_info=prior, preferred_worker=meta.get("preferred_worker","auto"),
                        economy=meta.get("economy",False),saver=meta.get("saver",False),reviewer=reviewer)
