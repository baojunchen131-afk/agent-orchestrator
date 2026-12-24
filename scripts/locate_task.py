"""从任意一条任务编号定位主任务的关键位置：主控、最新执行、子任务与工作树、决策批次、终审证据。只读。

用法：.venv/bin/python scripts/locate_task.py <任务编号> [--json]
默认读取当前配置的 Hub 数据目录（AGENT_HUB_HOME，默认 ~/.agent-hub）。
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import config, main_detail, main_tasks  # noqa: E402
from agent_hub.errors import HubError  # noqa: E402
from agent_hub.tasks import query, repository  # noqa: E402


def _main_of(task_id: str, settings, meta: dict) -> str:
    """任务所属的主任务。新记录读 main_id；旧记录没有身份字段，按主任务投影中的执行归属查找。"""
    if meta.get("main_id"):
        return meta["main_id"]
    for row in main_tasks.rebuild(settings)["tasks"]:
        if any(a.get("task_id") == task_id for a in row.get("attempts", [])):
            return row["main_id"]
    return task_id


def locate(task_id: str, settings) -> dict:
    root = settings.home / "tasks"
    try:
        folder = query.task_path(task_id, root)
    except HubError as exc:
        return {"task_id": task_id, "error": str(exc)}
    meta = repository.read_meta(folder, strict=False)
    main = _main_of(task_id, settings, meta)
    try:
        row = main_detail.build(settings, main)
    except HubError as exc:
        return {"task_id": task_id, "task_dir": str(folder), "main_id": main, "error": str(exc)}
    store = settings.home / "decisions" / f"{main}.json"
    batches = {}
    for item in row.get("decisions", []):
        batches.setdefault(item.get("batch") or "未分批", []).append(
            {"decision_id": item.get("decision_id"), "question": item.get("question"), "state": item.get("state")})
    review_id = row.get("review_id")
    review = query.status(root / review_id) if review_id else {}
    return {
        "task_id": task_id, "task_dir": str(folder), "role": meta.get("role"), "worker": meta.get("worker"),
        "main_id": main, "state": row.get("state"), "delivery": row.get("delivery"),
        "lead_id": row.get("lead_id"), "current_id": row.get("current_id"),
        "lead_rounds": [a["task_id"] for a in row.get("attempts", []) if a.get("role") == "lead"],
        "units": [{"unit_id": u["unit_id"], "task_id": u["task_id"], "status": u["status"], "done": u["done"],
                   "cwd": repository.read_meta(root / u["task_id"], strict=False).get("cwd"),
                   "branch": f"agent/{u['task_id']}" if repository.read_meta(root / u["task_id"], strict=False)
                   .get("isolated_child") else None} for u in row.get("units", [])],
        "decision_file": str(store) if store.exists() else None, "decision_batches": batches,
        "review_id": review_id, "review_verdict": review.get("verdict_value"),
        "review_stale": review.get("review_stale"), "review_dir": str(root / review_id) if review_id else None,
        "plan": _plan_path(root, row),
        "web": f"#/main/{main}/report",
    }


def _plan_path(root: Path, row: dict):
    """计划在主控链根目录（双阶段模式下主任务编号是规划者，计划仍在主控链上）。"""
    lead = row.get("lead_id")
    if not lead:
        return None
    chain = repository.read_meta(root / lead, strict=False).get("agent_root") or lead
    path = root / chain / "plan" / "PLAN.md"
    return str(path) if path.exists() else f"{path}（尚未生成）"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task_id")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    info = locate(args.task_id, config.load_settings())
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    for key, value in info.items():
        if isinstance(value, (list, dict)):
            print(f"{key}:")
            for item in (value.items() if isinstance(value, dict) else enumerate(value)):
                print("  ", json.dumps(item[1], ensure_ascii=False) if isinstance(value, list) else f"{item[0]}: {json.dumps(item[1], ensure_ascii=False)}")
        else:
            print(f"{key}: {value}")


if __name__ == "__main__":
    main()
