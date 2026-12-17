"""主任务人工决策。读时投影，写时按主任务互斥，派发前持久化批次。"""
import fcntl
import hashlib
import json
import time

from . import config, hub, main_detail, main_tasks

OPEN = {"pending", "deferred", "failed"}
ACTIONS = {"accept": "采纳", "choose": "选择", "answer": "答复", "ask": "追问",
           "reject": "拒绝", "defer": "搁置", "retry": "重新投递"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


def _path(settings, main):
    if not isinstance(main, str) or not hub.TASK_ID_RE.fullmatch(main):
        raise hub.HubError("主任务编号无效")
    return settings.home / "decisions" / (main + ".json")


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"items": {}, "requests": {}, "events": []}


def _questions(row, settings):
    if not row["needs_attention"]:
        return {}
    target = row["current_id"]
    members = {a["task_id"]: a for a in row["attempts"]}
    units = {u["unit_id"] for u in row["units"]}
    found = {}
    reports = {}

    def normalized(text):
        return " ".join(text.casefold().split()).rstrip("。?？")

    for unit in row["units"]:
        child = unit["task_id"]
        result = hub._status(settings.home / "tasks" / child)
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
            info = hub._status(settings.home / "tasks" / tid)
            info.update(worker=members[tid]["worker"], role=members[tid]["role"])
        for issue in info.get("hub_issues", []):
            if issue["action"] in ("user", "approval") or issue["level"] == "L3":
                add(tid, issue)
        rid = info.get("review_id")
        if rid not in members:
            info.pop("review_id", None)
        for old in hub.human_items(tid, info, settings):
            source = rid if old["source"] == "独立审查" and rid in members else tid
            add(source, {"question": old["text"], "reason": old["source"]})
        if tid == target or rid not in members:
            break
        tid = hub._status(settings.home / "tasks" / rid).get("autofix_id")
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
                issue["level"] = "L3"
        key = _hash([row["main_id"], target, issue])
        items[key] = dict(issue, decision_id=key, main_id=row["main_id"], main_title=row["prompt"],
                          target=target, revision=1, state="pending")
    return items


def _project(row, settings, store):
    active = _questions(row, settings)
    items = {**active, **store["items"]}
    resumes = {}
    for key, item in items.items():
        if item["state"] == "failed" and item.get("batch"):
            if not resumes:
                for attempt in row["attempts"]:
                    tid = attempt["task_id"]
                    meta = hub._safe_meta(settings.home / "tasks" / tid)
                    if meta.get("decision_batch"):
                        resumes[meta["decision_batch"]] = tid
            if item["batch"] in resumes:
                item.update(state="dispatched", resume_id=resumes[item["batch"]], error="")
        if key not in active and item["state"] in OPEN | {"answered"}:
            items[key] = dict(item, state="closed")
    return items, active


def view(row, settings):
    store = _load(_path(settings, row["main_id"]))
    items, _ = _project(row, settings, store)
    return list(items.values()), store["events"]


def inbox(settings):
    return [item for row in main_tasks.rebuild(settings)["tasks"] if row["needs_attention"]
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
        if row["is_running"] or any(a["status"] == "running" for a in row["attempts"]):
            raise hub.HubError("执行或审查仍在进行，结束后可重新投递")
        if any(a["task_id"] == target and a["status"] == "cancelled" for a in row["attempts"]):
            raise hub.HubError("任务已取消")
        if any(hub._safe_meta(settings.home / "tasks" / a["task_id"]).get("decision_batch") == batch
               for a in row["attempts"]):
            raise hub.HubError("该批答复已投递")
        return
    raise hub.HubError("主控已变更，请刷新")


def _answer(item, body):
    action = body.get("action")
    answer = body.get("answer", "")
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(answer, str):
        raise hub.HubError("答复格式错误")
    if (action == "retry") != (item["state"] == "failed"):
        raise hub.HubError("只有投递失败时可重投原答复")
    if action == "retry":
        return
    answer = answer.strip()
    if item["level"] == "L3" and action not in ("ask", "reject", "defer"):
        if action != "answer" or body.get("confirmed") is not True:
            raise hub.HubError("操作审批需要手写授权并确认")
    if action == "accept":
        answer = item.get("recommendation", "")
    if action == "choose" and answer not in item["options"]:
        raise hub.HubError("选项无效")
    if not answer and action not in ("defer", "reject"):
        raise hub.HubError("答复不能为空")
    item.update(response=action, answer=answer, state="deferred" if action == "defer" else "answered")


def respond(settings, decision_id, body):
    main = body.get("main_id")
    path = _path(settings, main)
    request = body.get("request_id")
    if not isinstance(request, str) or not 1 <= len(request.strip()) <= 128:
        raise hub.HubError("请求编号无效")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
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
        if any(a["task_id"] == item["target"] and a["status"] == "cancelled" for a in row["attempts"]):
            raise hub.HubError("任务已取消，答复失效")
        _answer(item, body)
        item["revision"] += 1
        store["items"][decision_id] = item
        store["requests"][request] = digest
        group = [items[key] for key in active]

        def save(title, detail):
            store["events"].append(dict(id=f"response:{decision_id}:{len(store['events'])}",
                                        at=time.time(), task_id=item["target"], kind="decision",
                                        title=title, detail=detail))
            config._atomic_write(path, json.dumps(store, ensure_ascii=False))

        title = "人工" + ACTIONS[body["action"]]
        detail = item["question"] + " " + item["answer"]
        if any(i["state"] in ("pending", "deferred") for i in group):
            save(title, detail)
            return item
        choices = [{k: i[k] for k in ("question", "unit_ids", "level", "response", "answer")} for i in group]
        batch = _hash([main, item["target"], sorted(active), choices])
        for i in group:
            i.update(batch=batch, state="failed", error="投递尚未确认，可重投原答复")
        save(title, detail)
        prompt = ("请按下列人工答复继续原任务。ask 只补充说明，reject 拒绝原方案，两者均未授权执行。"
                  "L3 仅限 answer 明确许可的操作。仅恢复受影响的子任务，保留已通过成果，重新验收并终审。\n"
                  + json.dumps(choices, ensure_ascii=False))
        try:
            result = hub.continue_task(item["target"], prompt, None, settings, decision_batch=batch)
        except (hub.HubError, ValueError, OSError, KeyError) as exc:
            for i in group:
                i.update(error=str(exc))
            save("投递失败", str(exc))
        else:
            for i in group:
                i.update(state="dispatched", resume_id=result["task_id"], error="")
            save("已投递主控", result["task_id"])
        return item
