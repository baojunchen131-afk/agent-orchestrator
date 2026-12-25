"""Plan3 C5：人工补验收。只追加记录，不改测试结果、裁判结论或原始执行记录。

记录在 <home>/manual-acceptance/<主任务>.json：每次确认写明时间、确认内容、对应的当前执行（版本）、验收依据、
实际跳过的步骤，以及确认时的交付结论。主任务只有在确认对应的仍是当前执行时，才显示为“人工确认交付”，
与自动验收通过（completed + 交付 passed）分开展示。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..infrastructure.locking import exclusive_lock
from ..infrastructure.storage import atomic_write

SKIPPABLE = ("集成测试", "独立审查", "验收清单取证", "返工复审")


def _path(settings, main_id: str) -> Path:
    from ..tasks.repository import validate_task_id
    validate_task_id(main_id)
    return settings.home / "manual-acceptance" / f"{main_id}.json"


def history(settings, main_id: str) -> list[dict]:
    try:
        return json.loads(_path(settings, main_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def confirm(settings, row: dict, *, note: str, evidence: str, skipped: list[str], request_id: str) -> dict:
    """确认交付。row 为当前主任务聚合行（main_detail.find 的结果）。同一请求编号重复提交只记录一次。"""
    if row.get("is_running") or row.get("state") in ("running", "validating", "reviewing", "attention"):
        raise ValueError("主任务仍在执行、验收中或等待人工处理，不能人工确认交付")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("请写明确认内容")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("请写明验收依据")
    if not isinstance(skipped, list) or any(s not in SKIPPABLE for s in skipped):
        raise ValueError("跳过的步骤只能是：" + "、".join(SKIPPABLE))
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 100:
        raise ValueError("请求编号无效")
    path = _path(settings, row["main_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(path.with_suffix(".lock")):
        entries = history(settings, row["main_id"])
        for e in entries:
            if e["request_id"] == request_id:
                return e
        entry = {"at": time.time(), "request_id": request_id, "note": note.strip()[:2000], "evidence": evidence.strip()[:4000],
                 "skipped": skipped, "current_id": row["current_id"], "delivery": row.get("delivery"),
                 "review_id": row.get("review_id"), "state": row.get("state")}
        entries.append(entry)
        atomic_write(path, json.dumps(entries, ensure_ascii=False, indent=2))
        return entry


def current(settings, row: dict) -> dict | None:
    """对应当前执行的最近一次人工确认；主任务有新的执行后旧确认失效。"""
    for e in reversed(history(settings, row["main_id"])):
        return e if e.get("current_id") == row.get("current_id") else None
    return None
