"""主任务人工决策。读时投影，写时按主任务互斥，派发前持久化批次。

D3 业务决策记忆：
- 决策卡正常回答可选仅本次/本任务/本项目
- 历史匹配按问题和项目、范围、有效期显示建议、来源
- 可撤销
- L3 不套用历史决策
- 兼容旧数据
"""
from contextlib import contextmanager
import hashlib
import json
import time

from . import blocker_of, explicit_question, issue_paths, report_fields, same_report_issue
from .. import config, hub, main_detail, main_tasks
from ..errors import ApprovalDenied
from ..infrastructure.locking import exclusive_lock
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository

OPEN = {"pending", "deferred", "failed"}
ACTIONS = {"accept": "采纳", "choose": "选择", "answer": "答复", "ask": "追问",
           "reject": "拒绝", "defer": "搁置", "retry": "重新投递",
           "recheck": "重新检测", "redispatch": "按新配置重新派发"}
ENV_ACTIONS = {"recheck", "redispatch", "ask", "defer", "reject", "retry"}  # 待环境配置卡只接受这些操作

# 决策范围
SCOPE_SESSION = "session"
SCOPE_TASK = "task"
SCOPE_PROJECT = "project"
VALID_SCOPES = (SCOPE_SESSION, SCOPE_TASK, SCOPE_PROJECT)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def _path(settings, main):
    if not isinstance(main, str) or not repository.TASK_ID_RE.fullmatch(main):
        raise hub.HubError("主任务编号无效")
    return settings.home / "decisions" / (main + ".json")


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path.with_suffix(".lock")):
        yield


def save(path, store, target, title, detail):
    store["events"].append(dict(id=f"decision:{target}:{len(store['events'])}", at=time.time(),
                                task_id=target, kind="decision", title=title, detail=detail))
    # 历史建议仅供当前页面参考，不能复制进其他决策的持久化记录。
    stored = {key: {k: v for k, v in item.items() if k != "matched_decision"}
              for key, item in store["items"].items()}
    config._atomic_write(path, json.dumps({**store, "items": stored}, ensure_ascii=False))


def choices(group):
    return [{k: i[k] for k in ("question", "unit_ids", "level", "response", "answer")} for i in group]


def received(settings, meta):
    """只向本轮审查提供主控已确认的答复。"""
    owner = meta.get("id")
    if not owner:
        return []
    store = _load(_path(settings, meta.get("main_id") or owner))
    return choices([i for i in store["items"].values() if i.get("received_by") == owner
                    and i.get("state") == "dispatched"])


def _busy(row):
    return any(a["status"] == "running" for a in row["attempts"])


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"items": {}, "requests": {}, "events": []}


_DISPLAY_ONLY = {"blocker", "paths", "report_notes"}


def _questions(row, settings):
    if not row["needs_attention"] or any(
        a["task_id"] == row["current_id"] and a["status"] == "cancelled" for a in row["attempts"]
    ):
        return {}
    target = row["current_id"]
    members = {a["task_id"]: a for a in row["attempts"]}
    units = {u["unit_id"] for u in row["units"]}
    found = {}
    reports = {}
    context = {}
    notes = {}  # 被结构化记录覆盖的汇报正文，作为卡片的补充说明

    def normalized(text):
        return " ".join(text.casefold().split()).rstrip("。?？")

    for unit in row["units"]:
        child = unit["task_id"]
        result = query.status(settings.home / "tasks" / child)
        for report in result.get("hub_issues", []):
            if report.get("action") == "report":
                reports.setdefault(normalized(report["question"]), []).append((child, unit["unit_id"], report))

    def add(tid, issue):
        key = normalized(issue["question"])
        if key in found and (issue.get("level") != "L3" or found[key]["level"] == "L3"):
            return
        found[key] = dict({"level": "L2", "options": []}, **issue, task_id=tid)
        found[key]["unit_ids"] = [u for u in issue.get("unit_ids", []) if u in units]
    tid = row["lead_id"] or target
    seen = set()
    while tid in members and tid not in seen:
        seen.add(tid)
        try:
            info = hub.get(tid, settings, tail_chars=0)
        except (hub.HubError, KeyError, OSError, ValueError):
            info = query.status(settings.home / "tasks" / tid)
            info.update(worker=members[tid]["worker"], role=members[tid]["role"])
        structured = info.get("hub_issues") or []
        covered = {normalized(i["question"]) for i in structured}
        for issue in structured:
            blocker = blocker_of(issue, bool(info.get("needs_human")))
            if blocker == "environment":
                add(tid, dict(issue, blocker="environment", paths=issue_paths(issue)))
            elif blocker:
                add(tid, dict(issue, blocker=blocker))
        rid = info.get("review_id")
        if rid not in members:
            info.pop("review_id", None)
        human = hub.human_items(tid, info, settings)
        single_report = sum(o["source"] != "独立审查" for o in human) == 1
        for old in human:
            source = rid if old["source"] == "独立审查" and rid in members else tid
            fields = report_fields(old["text"]) if old["source"] != "独立审查" else {}
            if fields:  # 带标签的汇报先与结构化记录对应：同一问题只补充展示内容
                matches = [k for k, v in found.items() if v["task_id"] == tid and v.get("action")
                           and (normalized(fields["question"]) == k
                                or ((single_report or structured) and same_report_issue(fields, v)))]
                if len(matches) == 1 and matches[0] not in context:
                    context[matches[0]] = fields
                    continue
            # A1：主控已给出结构化记录时，汇报正文只补充说明；只有明确的问句或授权请求且未被覆盖才兜底成题
            if structured and old["source"] != "独立审查" and (
                    not explicit_question(old["text"]) or normalized(old["text"]) in covered):
                notes.setdefault(tid, []).append(old["text"])
                continue
            if fields:
                add(source, {"reason": old["source"], **fields})
                continue
            add(source, {"question": old["text"], "reason": old["source"],
                         **{key: old[key] for key in ("unit_ids", "evidence") if key in old}})
        if tid == target or rid not in members:
            break
        tid = query.status(settings.home / "tasks" / rid).get("autofix_id")
    if not found:
        add(target, {"question": "原始问题缺失，请查看执行记录并补充说明或要求主控重新汇报。",
                     "reason": "当前执行或审查标记了人工处理，未找到问题正文。"})
    items = {}
    for question, issue in found.items():
        for child, uid, report in reports.get(question, []):
            issue.setdefault("sources", []).append(child)
            if uid not in issue["unit_ids"]:
                issue["unit_ids"].append(uid)
            for field in ("evidence", "tried", "impact"):
                if report.get(field) and not issue.get(field):
                    issue[field] = report[field]
            if report.get("level") == "L3":
                issue.update(level="L3", blocker="approval")  # 升为 L3 时同时成为待操作授权，配置变化不能代替授权
        # Plan3 新增的展示字段不参与编号，保证历史答复仍能对上同一决策
        key = _hash([row["main_id"], target, {k: v for k, v in issue.items() if k not in _DISPLAY_ONLY}])
        # 汇报只补充展示内容，不改变结构化审批的身份、等级或授权范围。
        if question in context:
            fields = context[question]
            for field in ("reason", "options", "recommendation"):
                if fields.get(field) and (not issue.get(field) or
                        (field == "reason" and issue[field].startswith("操作风险尚未说明"))):
                    issue[field] = fields[field]
        issue.setdefault("blocker", "approval" if issue.get("level") == "L3" else "decision")
        if notes.get(issue["task_id"]):
            issue["report_notes"] = notes[issue["task_id"]]
        items[key] = dict(issue, decision_id=key, main_id=row["main_id"], main_title=row["prompt"],
                          target=target, revision=1, state="pending")
    return items


def _project(row, settings, store):
    active = _questions(row, settings)
    items = {**active, **store["items"]}
    # 旧版把同一问拆成多个待办，原答复可能仍在等待其余碎片，尚未创建投递批次。
    # 只读展示原答复并要求再次确认，绝不因升级自动投递或重放已入队的批次。
    if active and all(items[k]["state"] == "answered" and not items[k].get("batch") for k in active):
        for k in active:
            items[k] = dict(items[k], **{f: active[k][f] for f in ("reason", "options", "recommendation") if f in active[k]},
                            state="pending",
                            error="原答复尚未投递，请核对合并后的问题并重新确认。")
    resumes = {}
    for key, item in items.items():
        if item["state"] in ("queued", "failed") and item.get("batch"):
            if not resumes:
                for attempt in row["attempts"]:
                    tid = attempt["task_id"]
                    meta = ownership.safe_meta(settings.home / "tasks" / tid)
                    if meta.get("decision_batch"):
                        resumes[meta["decision_batch"]] = tid
            if item["batch"] in resumes:
                item.update(state="dispatched", resume_id=resumes[item["batch"]], error="")
        if item["state"] == "queued" and key in active and not _busy(row):
            item.update(state="failed", error="主控已退出，尚未确认答复，可重投原答复")
        if key not in active and item["state"] in OPEN | {"answered", "queued"}:
            items[key] = dict(item, state="closed")
    _link_previous(items, active)
    from ..preferences import find_matching_decision
    for item in items.values():
        item.pop("matched_decision", None)
        if item.get("level") != "L3" and item["state"] in OPEN:
            match = find_matching_decision(settings, item["question"], row["project"], row["main_id"])
            if match:
                item["matched_decision"] = match
    return items, active


def _norm(text):
    return " ".join(str(text).casefold().split()).rstrip("。?？")


def _link_previous(items, active):
    """A4：同一主任务中，新一轮再次上报的同一问题关联上一轮已投递的答复（只读展示，不改状态）。"""
    done = {}
    for key, item in items.items():
        if key not in active and item.get("state") == "dispatched":
            done[(_norm(item["question"]), item.get("level"))] = dict(
                decision_id=key, answer=item.get("answer", ""), response=item.get("response"),
                resume_id=item.get("resume_id"), reused=item.get("response") == "reuse", scope=_scope(item))
    confirmed = [{"question": i["question"][:120], "answer": i.get("answer", "")}
                 for k, i in items.items() if k not in active and i.get("state") == "dispatched"
                 and i.get("response") in ("accept", "choose", "answer", "reuse", "redispatch")
                 and (i.get("action") in ("user", "approval") or i.get("blocker"))][-5:]  # 旧版汇报碎片不列入
    for key in active:
        item = items[key]
        if confirmed and item["state"] in OPEN:
            item["confirmed"] = confirmed  # 卡片首屏显示本主任务已确认的决定
        prev = done.get((_norm(item["question"]), item.get("level")))
        if prev and item["state"] in OPEN:
            item["previous"] = dict(prev, same_scope=prev["scope"] == _scope(item))


def _scope(item):
    """决定答复适用范围的字段：证据、影响、选项与涉及的路径。任一变化都要重新确认。"""
    return _hash([_norm(item.get("evidence", "")), _norm(item.get("impact", "")), item.get("options") or [],
                  sorted(item.get("paths") or [])])


def reusable(item) -> bool:
    """可以沿用上一轮答复的事项：L2 业务决策、上一轮是用户明确答复（不是沿用），且不是追问 / 拒绝 / 搁置。

    L3 审批与待环境配置永远需要用户重新处理。
    """
    prev = item.get("previous") or {}
    return (item.get("blocker", "decision") == "decision" and item.get("level") != "L3" and item["state"] == "pending"
            and bool(prev) and prev.get("same_scope") is True and not prev["reused"]
            and prev["response"] in ("accept", "choose", "answer"))


def view(row, settings):
    store = _load(_path(settings, row["main_id"]))
    items, _ = _project(row, settings, store)
    return list(items.values()), store["events"]


def inbox(settings):
    return [item for row in main_tasks.rebuild(settings)["tasks"] if not row["archived"] and row["needs_attention"]
            for item in view(row, settings)[0] if item["state"] in OPEN]


def check_target(settings, target, batch):
    """由 delegate 在派发锁内复查，防止手动续接或另一进程抢先派发。"""
    for row in main_tasks.rebuild(settings)["tasks"]:
        if row["current_id"] != target or not row["needs_attention"]:
            continue
        store = _load(_path(settings, row["main_id"]))
        keys = {key for key, item in store["items"].items() if item.get("batch") == batch}
        if not keys or keys != set(_questions(row, settings)):
            raise hub.HubError("待办内容已更新，请刷新后重新处理")
        if _busy(row):
            raise hub.HubError("执行或审查仍在进行，结束后可重新投递")
        if (settings.home / "tasks" / target / "cancel_requested").exists():
            raise hub.HubError("任务已取消")
        if any(ownership.safe_meta(settings.home / "tasks" / a["task_id"]).get("decision_batch") == batch
               for a in row["attempts"]):
            raise hub.HubError("该批答复已投递")
        from .. import recovery
        return recovery.scope(row, [store["items"][key] for key in keys])
    raise hub.HubError("主控已变更，请刷新")


def _answer(item, body):
    action = body.get("action")
    answer = body.get("answer", "")
    scope = body.get("scope", SCOPE_SESSION)
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(answer, str):
        raise hub.HubError("答复格式错误")
    if scope not in VALID_SCOPES:
        raise hub.HubError(f"scope 必须是 {VALID_SCOPES} 之一")
    if (action == "retry") != (item["state"] == "failed"):
        raise hub.HubError("只有投递失败时可重投原答复")
    if action == "retry":
        return
    answer = answer.strip()
    if item.get("blocker") == "environment":
        if action not in ENV_ACTIONS:
            raise hub.HubError("待环境配置的事项请先修改配置并重新检测，不能用答复代替配置")
    elif action in ("recheck", "redispatch"):
        raise hub.HubError("只有待环境配置的事项可以重新检测或按新配置重新派发")
    if action == "redispatch":
        if not (item.get("preflight") or {}).get("ok"):
            raise hub.HubError("重新检测尚未通过，不能重新派发")
        answer = "配置已更新并通过重新检测，按新配置继续执行：" + "、".join(item.get("paths") or [])
    if item["level"] == "L3" and action not in ("ask", "reject", "defer"):
        if action != "answer" or body.get("confirmed") is not True:
            raise ApprovalDenied("操作审批需要手写授权并确认")
        # L3 决策不记录到偏好设置
        scope = SCOPE_SESSION
    if action == "accept":
        answer = item.get("recommendation", "")
    if action == "choose" and answer not in item["options"]:
        raise hub.HubError("选项无效")
    if not answer and action not in ("defer", "reject"):
        raise hub.HubError("答复不能为空")
    item.update(response=action, answer=answer, state="deferred" if action == "defer" else "answered")
    # 记录决策范围
    if action in ("accept", "choose", "answer") and scope != SCOPE_SESSION:
        item["scope"] = scope


def respond(settings, decision_id, body):
    main = body.get("main_id")
    path = _path(settings, main)
    request = body.get("request_id")
    if not isinstance(request, str) or not 1 <= len(request.strip()) <= 128:
        raise hub.HubError("请求编号无效")
    with locked(path):
        row = main_detail.find(settings, main)
        store = _load(path)
        items, active = _project(row, settings, store)
        digest = _hash([decision_id, body])
        if request in store["requests"]:
            if store["requests"][request] != digest:
                raise hub.HubError("请求编号已用于其他答复")
            return items[decision_id]
        item = items.get(decision_id)
        if decision_id not in active or item["state"] not in OPEN:
            raise hub.HubError("事项已处理或主控已变更，请刷新")
        if type(body.get("revision")) is not int or body["revision"] != item["revision"]:
            raise hub.HubError("事项版本已变化，请刷新")
        if (settings.home / "tasks" / item["target"] / "cancel_requested").exists():
            raise hub.HubError("任务已取消，答复失效")
        if body.get("action") in ("recheck", "redispatch") and item.get("blocker") == "environment":
            # 每次重新派发前都在锁内用最新配置再查一次，防止检测之后配置又被改动
            item["preflight"] = _preflight(settings, row, item)
            if body["action"] == "recheck":
                item["revision"] += 1
                store["items"][decision_id] = item
                store["requests"][request] = digest
                save(path, store, item["target"], "重新检测",
                     "通过" if item["preflight"]["ok"] else "仍不满足：" + "、".join(item["preflight"]["missing"]))
                return item
        item.pop("matched_decision", None)
        _answer(item, body)
        item.pop("error", None)
        item["revision"] += 1
        store["items"][decision_id] = item
        store["requests"][request] = digest
        group = [items[key] for key in active]

        title = "人工" + ACTIONS[body["action"]]
        detail = item["question"] + " " + item["answer"]

        # 记录决策到偏好设置（L2 业务决策且非 session 范围）
        if item.get("scope") and item.get("level") != "L3" and body.get("action") in ("accept", "choose", "answer"):
            try:
                from .. import preferences
                preferences.record_decision(
                    settings,
                    question=item["question"],
                    answer=item["answer"],
                    scope=item["scope"],
                    project=row.get("project"),
                    main_id=main,
                    source="user",
                )
            except Exception:
                item["memory_warning"] = "决策记忆保存失败，本次答复仍按原流程处理"
                detail += " · " + item["memory_warning"]

        if any(i["state"] in ("pending", "deferred") for i in group):
            save(path, store, item["target"], title, detail)
            return item
        batch = _hash([main, item["target"], sorted(active), choices(group)])
        for i in group:
            i.update(batch=batch, state="queued", error="")
        save(path, store, item["target"], title, detail)
        # 退出钩子可能在首次写入之前已经检查过队列，锁内重新查询一次。
        target = settings.home / "tasks" / item["target"]
        if query.status(target)["status"] == "lost" and body["action"] != "retry":
            for i in group:
                i.update(state="failed", error="主控进程丢失，请核对后手动重投")
            save(path, store, item["target"], "等待人工接管", batch)
        elif not _busy(main_detail.find(settings, main)):  # 以锁内重新读取的状态为准
            _launch(settings, path, store, group, manual_retry=body["action"] == "retry")
        return item


def _preflight(settings, row, item):
    from ..execution import preflight
    project = row.get("project") or query.safe_meta(settings.home / "tasks" / item["target"]).get("cwd") or ""
    protected = config.protected_dirs(settings)
    # 与 launch 一致：只有 Kiro 主控按 kiro_write_scope 放宽；百炼、Codex 主控只能写目标目录
    lead = query.safe_meta(settings.home / "tasks" / item["target"]).get("worker")
    result = preflight.check(settings, project, item.get("paths") or [], lead == "kiro", protected=protected)
    return dict(result, at=time.time(), config=preflight.fingerprint(settings, protected))


def _launch(settings, path, store, group, *, manual_retry=False):
    target, batch = group[0]["target"], group[0]["batch"]
    for item in group:  # A3：真正派发前再核对一次权限，配置未满足时不启动无效续跑
        if item.get("blocker") == "environment" and item.get("response") == "redispatch":
            row = main_detail.find(settings, item["main_id"])
            check = _preflight(settings, row, item)
            item["preflight"] = check
            if not check["ok"]:
                for i in group:
                    i.update(state="failed", error="派发前复查未通过：" + "、".join(check["missing"]) + " 不可写")
                save(path, store, target, "派发前复查未通过", "、".join(check["missing"]))
                return
    prompt = ("请按下列人工答复继续原任务。ask 只补充说明，reject 拒绝原方案，两者均未授权执行。"
              "L3 仅限 answer 明确许可的操作。仅恢复受影响的子任务，保留已通过成果，重新验收并终审。\n"
              + json.dumps(choices(group), ensure_ascii=False))
    try:
        result = hub.continue_task(target, prompt, None, settings, decision_batch=batch, manual_retry=manual_retry)
    except (hub.HubError, ValueError, OSError, KeyError) as exc:
        for item in group:
            item.update(state="failed", error=str(exc))
        save(path, store, target, "投递失败", str(exc))
    else:
        for item in group:
            item.update(state="dispatched", resume_id=result["task_id"], error="")
        save(path, store, target, "已投递主控", result["task_id"])


def respond_many(settings, main, answers, request):
    """A4：同一主任务的一组相关事项一次提交，后端逐项记录；L3 仍需逐项确认。先整体校验，任一无效则都不写入。"""
    if not isinstance(answers, list) or not answers or len(answers) > 50:
        raise hub.HubError("answers 必须是 1 到 50 项的列表")
    if not isinstance(request, str) or not 1 <= len(request.strip()) <= 100:
        raise hub.HubError("请求编号无效")
    ids = [a.get("decision_id") if isinstance(a, dict) else None for a in answers]
    if len(set(ids)) != len(ids) or not all(isinstance(i, str) for i in ids):
        raise hub.HubError("每个事项只能出现一次")
    path = _path(settings, main)
    with locked(path):
        row = main_detail.find(settings, main)
        store = _load(path)
        items, active = _project(row, settings, store)
        for a in answers:
            if store["requests"].get(f"{request}:{a['decision_id']}"):
                continue  # 已处理过的子请求，重复提交时跳过校验
            item = items.get(a["decision_id"])
            if a["decision_id"] not in active or item["state"] not in OPEN:
                raise hub.HubError("事项已处理或主控已变更，请刷新")
            if a.get("revision") != item["revision"]:
                raise hub.HubError("事项版本已变化，请刷新")
            _answer(dict(item), {k: v for k, v in a.items() if k not in ("decision_id", "revision")})
    for a in answers:
        respond(settings, a["decision_id"], dict(a, main_id=main, request_id=f"{request}:{a['decision_id']}"))
    latest = {i["decision_id"]: i for i in view(main_detail.find(settings, main), settings)[0]}
    return [latest[a["decision_id"]] for a in answers]


def drain(settings, main):
    """最后一个执行退出后领取未交付的批次；若新一轮只重复问了已明确答复的 L2 问题，沿用答复投递一次。GET 不触发续跑。"""
    path = _path(settings, main)
    if not path.exists():
        return
    with locked(path):
        store = _load(path)
        queued = any(i["state"] == "queued" for i in store["items"].values())
        row = main_detail.find(settings, main)
        if _busy(row) or not row["needs_attention"]:
            return
        if not queued:
            items, active = _project(row, settings, json.loads(json.dumps(store)))  # 只读计算，不改动已存记录
            if active and all(reusable(items[k]) for k in active):
                group = []
                for k in active:
                    item = dict(items[k], response="reuse", answer=items[k]["previous"]["answer"], state="answered",
                                revision=items[k]["revision"] + 1)
                    item.pop("matched_decision", None)
                    store["items"][k] = item
                    group.append(item)
                batch = _hash([main, group[0]["target"], sorted(active), choices(group)])
                for item in group:
                    item.update(batch=batch, state="queued", error="")
                save(path, store, group[0]["target"], "沿用已确认的答复", "、".join(i["question"][:40] for i in group))
                _launch(settings, path, store, group)
            return
        active = _questions(row, settings)
        group = [store["items"].get(key, {}) for key in active]
        if (not group or any(i.get("state") != "queued" for i in group)
                or len({i["batch"] for i in group}) != 1):
            return
        if any(a["status"] in ("cancelled", "lost", "timeout") for a in row["attempts"]
               if a["task_id"] in (row["current_id"], row.get("review_id"))):
            return
        _launch(settings, path, store, group)
