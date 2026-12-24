"""需求变更以主任务为单位串行确认，在当前主控安全收尾时续接。"""
import json
import re
import secrets
import time

from .. import config, hub, main_detail, intervention
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository

CHANGE_PENDING = "pending"
CHANGE_CONFIRMED = "confirmed"


class ChangeError(hub.HubError):
    pass


def _changes_file(settings, main_id):
    if not repository.TASK_ID_RE.fullmatch(main_id):
        raise ChangeError("主任务编号无效")
    return settings.home / "changes" / main_id / "changes.json"


def _load_changes(path):
    if not path.exists():
        return {"version": 0, "changes": [], "pending_change": None}
    try:
        data = json.loads(path.read_text())
        if (isinstance(data["changes"], list) and isinstance(data["version"], int)
                and all(isinstance(c, dict) for c in data["changes"])):
            return data
    except (ValueError, TypeError, KeyError, OSError):
        pass
    raise ChangeError("变更记录损坏，请核对原始文件")


def _atomic_write(path, data):
    config._atomic_write(path, json.dumps(data, ensure_ascii=False))


def _active(settings, main):
    row = main_detail.find(settings, main)
    tid = row["current_id"]
    directory = hub.task_path(tid, settings)
    if (row.get("direct") or row.get("state") != "running" or
            (directory / "closing").exists() or (directory / "cancel_requested").exists()
            or any(a["role"] != "lead" for a in row.get("attempts", []) if a["task_id"] == tid)):
        raise ChangeError("主控已结束或正在收尾，预览过期")
    return row, directory


def _impact(row, directory, text):
    from ..acceptance import normalize, AcceptanceError
    meta = ownership.safe_meta(directory)
    items = (meta.get("acceptance") or {}).get("items", [])
    try:
        proposed = normalize([i["text"] for i in items] + [text])
        if len(proposed) <= len(items):
            raise ChangeError("追加需求与已有验收项重复")
    except AcceptanceError as exc:
        raise ChangeError(str(exc)) from exc
    done = set()
    for a in reversed(row.get("attempts", [])):
        if a["role"] != "lead":
            continue
        last = query.status(directory.parent / a["task_id"]).get("acceptance")
        if last:
            done = {i["id"] for i in last["items"] if i.get("passed") and i.get("evidence")}
            break
    for i in (query.status(directory).get("acceptance") or {}).get("items", []):
        if i.get("passed") and i.get("evidence"):
            done.add(i["id"])
    def mentioned(key):
        return bool(re.search(r"(?<![A-Za-z0-9_-])" + re.escape(key) + r"(?![A-Za-z0-9_-])", text))
    units = [u["unit_id"] for u in row.get("units", []) if u.get("unit_id") and
             (mentioned(u["unit_id"]) or (not u.get("done") and not u.get("optional")))]
    invalid = [i["id"] for i in items if i["id"] not in done or mentioned(i["id"]) or i["text"] in text]
    kept = [i["id"] for i in items if i["id"] not in invalid]
    return dict(affected_units=units, invalidated_acceptance_items=invalid, preserved_acceptance_items=kept)


def append_requirement(main_id, requirement_text, reason, settings):
    text, reason = requirement_text.strip(), reason.strip()
    if not text or not reason or len(reason) > 1000:
        raise ChangeError("请填写追加需求和变更原因，原因最多 1000 字")
    path = _changes_file(settings, main_id)
    with intervention.locked(path):
        row, directory = _active(settings, main_id)
        data = _load_changes(path)
        prior = data.get("pending_change")
        if prior and time.time() - prior["created_at"] < 600:
            raise ChangeError("已有待确认变更")
        if any(c.get("delivery") in ("queued","failed") for c in data["changes"]):
            raise ChangeError("已有确认的需求等待续接")
        impact = _impact(row, directory, text)
        meta = ownership.safe_meta(directory)
        original = meta.get("original_prompt") or meta.get("prompt") or row.get("prompt", "")
        affected = set(impact["affected_units"])
        plan_diff = ["~ 复核 " + u["unit_id"] + " " + str(u.get("title") or "")
                     for u in row.get("units", []) if u.get("unit_id") in affected]
        plan_diff.append("+ 追加验收 " + text)
        cid = secrets.token_hex(12)
        item = dict(id=cid, change_id=cid, target=directory.name, status=CHANGE_PENDING,
                    requirement_text=text, reason=reason, previous_version=data["version"],
                    created_at=time.time(), **impact,
                    cost_estimate={"lead": 1, "review": 1, "possible_rework": len(impact["affected_units"])},
                    diff=f"保留原需求：{original}\n原因：{reason}\n预计计划变更\n" + "\n".join(plan_diff))
        data["pending_change"] = item
        _atomic_write(path, data)
        return item


def _resolve(main, cid, settings, accept):
    path = _changes_file(settings, main)
    with intervention.locked(path):
        data = _load_changes(path)
        item = data.get("pending_change")
        if not item or item["id"] != cid:
            raise ChangeError("没有待确认的变更，请刷新")
        if accept:
            if time.time() - item["created_at"] >= 600:
                raise ChangeError("变更已过期")
            row, directory = _active(settings, main)
            impact = _impact(row, directory, item["requirement_text"])
            if directory.name != item["target"] or any(item[k] != v for k, v in impact.items()):
                raise ChangeError("主控或影响范围已改变，预览过期，请取消后重建")
            data["version"] += 1
            item.update(status=CHANGE_CONFIRMED, confirmed_at=time.time(), version=data["version"], delivery="queued")
        else:
            item.update(status="rejected")
        data["changes"].append(item)
        data["pending_change"] = None
        _atomic_write(path, data)
        return item


def confirm_change(main_id, change_id, settings):
    return _resolve(main_id, change_id, settings, True)


def reject_change(main_id, change_id, settings):
    return _resolve(main_id, change_id, settings, False)


def get_pending_change(main_id, settings):
    item = _load_changes(_changes_file(settings, main_id)).get("pending_change")
    return item if item and time.time() - item["created_at"] < 600 else None


def list_changes(main_id, settings):
    return _load_changes(_changes_file(settings, main_id))["changes"][::-1]


def queued(path):
    if path.exists():
        with intervention.locked(path):
            return any(c.get("delivery") == "queued"
                       for c in _load_changes(path)["changes"])
    return False


def deliver(settings, main, tid, *, retry_id=None):
    path = _changes_file(settings, main)
    with intervention.locked(path):
        data = _load_changes(path)
        for item in data["changes"]:
            if retry_id is not None:
                if item.get("id") != retry_id or item.get("delivery") != "failed":
                    continue
                row = main_detail.find(settings, main)
                if (row["current_id"] != tid or row["is_running"] or row.get("manual")
                        or row.get("needs_attention")):
                    raise ChangeError("主控状态已变化，请刷新后重试")
            elif item.get("delivery") != "queued":
                continue
            elif main_detail.find(settings, main)["current_id"] != tid:
                return
            meta = ownership.safe_meta(hub.task_path(tid, settings))
            checks = [i["text"] for i in (meta.get("acceptance") or {}).get("items", [])]
            extra = f"已确认的追加需求 v{item['version']}：{item['requirement_text']}\n变更原因：{item['reason']}"
            try:
                task = hub.continue_task(tid, extra, None, settings, acceptance=checks+[item["requirement_text"]],
                                         acceptance_reason=item["reason"])
                item.pop("error", None)
                item.update(delivery="dispatched", successor=task["task_id"])
            except (hub.HubError, ValueError, OSError) as e:
                item.update(delivery="failed", error=str(e))
            _atomic_write(path, data)
            return item
        if retry_id is not None:
            raise ChangeError("该变更不存在或已投递，请刷新")
