"""主控通过 MCP 发布一组问题，按批次领取并确认答复。"""
import json
import os

from . import config, hub, intervention, issues, main_detail, routing


def pending(directory):
    try:
        return json.loads((directory / "live-decisions.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def _request(group):
    return intervention._hash([{k: v for k, v in issue.items() if k != "live_request"} for issue in group])


def _confirmed(store, owner, group):
    receipts = store.get("receipts", {}).get(owner, {})
    if receipts or group[0].get("live_request"):
        return receipts.get(_request(group))
    return store.get("acknowledged", {}).get(owner)


def exchange(settings, questions=None, ack_batch=""):
    owner = os.environ.get(hub.PARENT_ENV, "")
    directory = hub.task_path(owner, settings)
    meta = hub._safe_meta(directory)
    if not routing.lead(meta) or meta.get("parent_id"):
        raise hub.HubError("仅当前主控可以处理人工决策")
    main = meta.get("main_id") or owner
    path = intervention._path(settings, main)
    live = directory / "live-decisions.json"
    # 与答复投递保持相同锁顺序。发布和确认不能跨过主控关闭派发入口的时点。
    with intervention.locked(path), hub._lock(settings):
        row = main_detail.find(settings, main)
        if (row["current_id"] != owner or hub._status(directory)["status"] != "running"
                or any((directory / name).exists() for name in ("cancel_requested", "closing", "validating"))):
            raise hub.HubError("主控已退出或开始收尾")
        store = intervention._load(path)
        current = pending(directory)
        receipts = store.setdefault("receipts", {}).setdefault(owner, {})
        last = store.get("acknowledged", {}).get(owner)
        # 确认已落盘但进程在删除问题文件前中断。只清除对应请求。
        if current and _confirmed(store, owner, current):
            live.unlink(missing_ok=True)
            current = []
        if not questions and ack_batch and (ack_batch == last or ack_batch in receipts.values()):
            return {"state": "acknowledged", "batch": ack_batch}
        if questions:
            if ack_batch:
                raise hub.HubError("上报和确认需分开调用")
            parsed = issues.classify(questions, lead=True)
            if len(parsed) != len(questions) or any(i["action"] not in ("user", "approval") for i in parsed):
                raise hub.HubError("请只提交需用户答复的独立问题，并提供级别、证据及理由")
            units = {u["unit_id"] for u in row["units"]}
            if any(set(i["unit_ids"]) - units for i in parsed):
                raise hub.HubError("子任务不属于当前主任务")
            request = _request(parsed)
            if request in receipts:
                return {"state": "acknowledged", "batch": receipts[request]}
            if current and request != _request(current):
                raise hub.HubError("请先处理上一批问题")
            if not current:
                if last and not receipts:
                    # 兼容升级前只保存了最后一次确认编号的记录。
                    receipts["legacy"] = last
                if receipts:
                    parsed = [dict(i, live_request=request) for i in parsed]
                config._atomic_write(live, json.dumps(parsed, ensure_ascii=False))
                intervention.save(path, store, owner, "主控请求人工决定", "、".join(i["question"] for i in parsed))
                current = parsed
                row = main_detail.find(settings, main)
        if not current:
            if ack_batch:
                raise hub.HubError("无待确认答复")
            return {"state": "idle"}
        items, active = intervention._project(row, settings, store)
        group = [items[key] for key in active]
        ready = group and all(i["state"] == "queued" for i in group)
        if not ready:
            if ack_batch:
                raise hub.HubError("答复尚未就绪")
            return {"state": "pending"}
        batch = group[0]["batch"]
        from . import recovery
        scope = recovery.scope(row, group)
        previous = meta.get("recovery")
        if previous is not None and (scope is None or not set(scope) <= set(previous)):
            raise hub.HubError("不能扩大原恢复范围，请在最终汇报中说明新增问题")
        if not ack_batch:
            return {"state": "ready", "batch": batch, "answers": intervention.choices(group), "recovery": scope}
        if ack_batch != batch or any(i["batch"] != batch for i in group):
            raise hub.HubError("答复批次不匹配")
        for item in group:
            item.update(state="dispatched", received_by=owner)
        scopes = store.setdefault("scopes", {})
        if scope is not None:
            combined = {**(scopes.get(owner) or {}), **scope}
            denied = set(store.get("denied_units", {}).get(owner, []))
            denied.difference_update(uid for item in group for uid in item["unit_ids"])
            for item in group:
                if item["response"] in ("ask", "reject"):
                    for uid in item["unit_ids"]:
                        combined.pop(uid, None)
                        denied.add(uid)
            store.setdefault("denied_units", {})[owner] = sorted(denied)
            scopes[owner] = combined
        receipts[_request(current)] = batch
        store.setdefault("acknowledged", {})[owner] = batch
        intervention.save(path, store, owner, "运行中主控已确认答复", batch)
        live.unlink(missing_ok=True)
        return {"state": "acknowledged", "batch": batch}


def close(directory, meta, result):
    """与最后一个 MCP 请求串行。未确认的问题移交到原任务结果，禁止提前终审。"""
    path = directory.parent.parent / "decisions" / ((meta.get("main_id") or directory.name) + ".json")
    with intervention.locked(path):
        questions = pending(directory)
        if questions and _confirmed(intervention._load(path), directory.name, questions):
            return
        if questions and result["status"] != "cancelled":
            result.update(needs_human=True, hub_issues=questions + result.get("hub_issues", []),
                          review_skipped="等待人工决策后续跑并验收")
