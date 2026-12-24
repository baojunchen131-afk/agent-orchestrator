"""终审归属和重试暂停。只使用本任务链已结束的尝试，不根据日志静默做决定。"""
import hashlib
import json
from pathlib import Path

from .. import hub, recovery
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def assign(row, root, files, issues):
    """裁判给出文件和验收项，Hub 根据执行记录核对归属。共享文件和缺失证据交主控。"""
    owners = {}
    for attempt in row["attempts"]:
        uid = attempt.get("unit_id")
        if not uid or attempt.get("role") != "worker":
            continue
        directory = root / attempt["task_id"]
        result = query.status(directory)
        if result.get("status") != "succeeded":
            continue
        for name in result.get("changed_files", []):
            owners.setdefault(name, set()).add(uid)
    mapped = []
    for issue in issues:
        name = issue.get("file")
        candidates = owners.get(name, set()) if isinstance(name, str) and name in files else set()
        uid = next(iter(candidates)) if len(candidates) == 1 else None
        acceptance = issue.get("acceptance")
        mapped.append({**issue, "unit_id": uid,
                       "acceptance": acceptance.strip() if isinstance(acceptance, str) else ""})
    return mapped


def repair_scope(row, issues):
    protected = {i["unit_id"] for i in issues if i["needs_human"]}
    ids = {i["unit_id"] for i in issues if i["severity"] in ("high", "medium")
           and i["unit_id"] and i["unit_id"] not in protected}
    return recovery.scope(row, [{"unit_ids": list(ids), "response": "answer"},
                                {"unit_ids": list(protected), "response": "reject"}])


def rejection(root, lead, review_id, issues):
    """自动返工链在手动续接处截断。比较相邻驳回和已送审内容的回退。"""
    signature = digest(sorted((" ".join(str(i.get("file", "")).split()),
                               " ".join(str(i.get("problem", "")).casefold().split()))
                              for i in issues))
    evidence = {"rejection_key": signature}
    version = query.status(root / lead).get("review_digest")
    seen = [review_id]
    while len(seen) < 6:
        meta = ownership.safe_meta(root / lead)
        prior = meta.get("continue_of")
        if meta.get("source") != "autofix" or not repository.TASK_ID_RE.fullmatch(prior or ""):
            break
        result = query.status(root / prior)
        rid = result.get("review_id")
        if not repository.TASK_ID_RE.fullmatch(rid or "") or rid in seen:
            break
        check = query.status(root / rid)
        if check.get("autofix_id") != lead or check.get("verdict_value") != "fail":
            break
        seen.append(rid)
        reason = None
        if version and version == result.get("review_digest"):
            reason = "返工后送审内容未变化" if len(seen) == 2 else "送审内容回退到此前被驳回的版本"
        elif len(seen) == 2 and signature == check.get("rejection_key"):
            reason = "连续两次收到相同驳回"
        if reason:
            evidence.update(retry_pause={"reason": reason, "attempts": seen},
                            autofix_skipped=reason + "，已暂停自动返工，请主控核对")
            break
        lead = prior
    return evidence


def child_failure(directory: Path, meta, result):
    """连续三次相同错误或五次失败暂停本条重试链。显式人工续跑开启新的重试窗口。"""
    if result["status"] not in ("failed", "timeout", "lost"):
        return
    error = result.get("error") or query._tail(directory / "stderr.log", 1500)
    key = digest([result["status"], result.get("exit_code"), " ".join(error.split())])
    result["failure_key"] = key
    attempts = [directory.name]
    current = meta
    repeated = True
    while len(attempts) < 5:
        prior = current.get("retry_of")
        if not repository.TASK_ID_RE.fullmatch(prior or "") or prior in attempts:
            break
        folder = directory.parent / prior
        current = ownership.safe_meta(folder)
        if current.get("parent_id") != meta["parent_id"]:
            break
        previous = query.status(folder)
        if previous.get("status") not in ("failed", "timeout", "lost"):
            break
        attempts.append(prior)
        repeated = repeated and previous.get("failure_key") == key
        if len(attempts) >= 3 and meta.get("saver"):
            result["retry_pause"] = {"reason": "连续三次执行失败，已暂停，请复制交接摘要", "attempts": attempts}
            return
        if (len(attempts) >= 3 and repeated) or len(attempts) == 5:
            reason = "子任务连续三次相同错误" if repeated else "子任务连续五次未成功"
            result["retry_pause"] = {"reason": reason, "attempts": attempts}
            return
