"""任务模板统计功能。

模板存储在 settings.home/templates.json，包含六种预设模板：
- daily-coding: 日常编码
- complex-refactor: 复杂重构
- bug-fix: Bug 修复
- code-review: 代码审查
- docs: 文档整理
- economy: 经济模式

统计按模板分类计算交付率、失败次数、返工次数和费用。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

# 六种预设模板
TEMPLATES = {
    "daily-coding": {
        "name": "日常编码",
        "controller": "kiro",
        "preferred_worker": "kiro",
        "economy": False,
        "description": "常规编码任务，优先使用 Kiro",
    },
    "complex-refactor": {
        "name": "复杂重构",
        "controller": "kiro",
        "preferred_worker": "codex",
        "economy": False,
        "description": "跨文件重构、架构调整等复杂任务",
    },
    "bug-fix": {
        "name": "Bug 修复",
        "controller": "kiro",
        "preferred_worker": "dsh",
        "economy": False,
        "description": "Bug 定位和修复，适合 DSH 批量处理",
    },
    "code-review": {
        "name": "代码审查",
        "controller": "kiro",
        "preferred_worker": "kiro",
        "reviewer": "claude",
        "economy": False,
        "description": "代码审查和质量检查",
    },
    "docs": {
        "name": "文档整理",
        "controller": "kiro",
        "preferred_worker": "workbuddy",
        "economy": False,
        "description": "文档编写、报告生成等",
    },
    "economy": {
        "name": "经济模式",
        "controller": "kiro",
        "preferred_worker": "dsh",
        "economy": True,
        "description": "节省额度，限制子任务数和返工次数",
    },
}

# 允许更新的模板字段
EDITABLE_FIELDS = {"name", "controller", "preferred_worker", "reviewer", "economy", "description"}
VALID_CONTROLLERS = {"kiro", "codex", "claude"}
VALID_WORKERS = {"kiro", "codex", "dsh", "claude", "workbuddy"}


def default_templates() -> dict:
    """返回默认模板定义。"""
    return {k: dict(v) for k, v in TEMPLATES.items()}


def load_templates(home: Path) -> dict:
    """加载模板配置，文件不存在时返回默认模板。"""
    path = home / "templates.json"
    if not path.exists():
        return default_templates()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default_templates()
        # 合并默认模板，确保所有模板都存在
        result = default_templates()
        for key, fields in data.items():
            if key not in result:
                continue
            try:
                validate_template_updates(fields)
            except ValueError:
                continue
            result[key].update(fields)
        return result
    except (json.JSONDecodeError, OSError):
        return default_templates()


def save_templates(home: Path, templates: dict) -> None:
    """保存模板配置到文件。"""
    path = home / "templates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    from .config import _atomic_write
    _atomic_write(path, json.dumps(templates, ensure_ascii=False, indent=2))


def validate_template_updates(updates: dict) -> None:
    """验证模板更新字段。"""
    if not isinstance(updates, dict) or any(
        not isinstance(v, str) or (k != "description" and not v.strip()) for k, v in updates.items() if k != "economy"
    ):
        raise ValueError("模板字段需为非空文本")
    unknown = set(updates.keys()) - EDITABLE_FIELDS
    if unknown:
        raise ValueError(f"不允许修改的字段: {', '.join(unknown)}")

    controller = updates.get("controller")
    if controller is not None and controller not in VALID_CONTROLLERS:
        raise ValueError(f"controller 必须是: {', '.join(VALID_CONTROLLERS)}")

    worker = updates.get("preferred_worker")
    from .agents import names
    valid = VALID_WORKERS | set(names())
    if worker is not None and worker not in valid:
        raise ValueError(f"preferred_worker 必须是: {', '.join(sorted(valid))}")

    reviewer = updates.get("reviewer")
    if reviewer is not None and reviewer not in ("auto", "claude", "codex"):
        raise ValueError("裁判必须为 auto、claude 或 codex")

    economy = updates.get("economy")
    if "economy" in updates and not isinstance(economy, bool):
        raise ValueError("economy 必须是布尔值")


def update_template(home: Path, template_id: str, updates: dict) -> dict:
    """更新指定模板的字段。"""
    from .intervention import locked
    with locked(home / "templates.json"):
        templates = load_templates(home)
        if template_id not in templates:
            raise ValueError(f"模板不存在: {template_id}")
        validate_template_updates(updates)
        templates[template_id].update(updates)
        save_templates(home, templates)
        return templates


def template_stats(settings, days: int = 7, *, snapshot=None) -> dict:
    """按模板统计任务执行情况。

    返回:
        templates: 按模板 ID 分组的统计
        saver: saver 模式任务的统计
    """
    from . import main_tasks

    now = time.time()
    since = now - days * 86400

    def empty(name):
        return dict(name=name, total=0, passed=0, failed=0, executions=0, rework_count=0,
                    cost_usd_known=0.0, cost_unknown_count=0)

    groups = {key: empty(t["name"]) for key, t in load_templates(settings.home).items()}
    saver = empty("极致省额")
    rows, records = snapshot or main_tasks.statistics_snapshot(settings)
    data = {d.name: (meta, result) for d, meta, result in records}
    for row in rows:
        origin = data.get(row["main_id"], ({}, {}))[0]
        group = groups.get(origin.get("template"))
        for target in (group, saver if origin.get("saver") else None):
            if target is None:
                continue
            if (origin.get("created_at") or 0) >= since:
                target["total"] += 1
                target["passed"] += int(row.get("state") == "completed")
            for attempt in row["attempts"]:
                meta, result = data.get(attempt["task_id"], ({}, {}))
                if (meta.get("created_at") or 0) < since:
                    continue
                target["executions"] += 1
                target["failed"] += int(result.get("status") in ("failed", "lost", "timeout"))
                target["rework_count"] += int(bool(meta.get("retry_of") or meta.get("source") == "autofix"))
                cost = result.get("total_cost_usd")
                if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                    target["cost_usd_known"] += cost
                else:
                    target["cost_unknown_count"] += 1
    for g in [saver, *groups.values()]:
        g["delivery_rate"] = round(g["passed"] / g["total"], 3) if g["total"] else None
        g["failure_rate"] = round(g["failed"] / g["executions"], 3) if g["executions"] else None
        g["cost_usd_known"] = round(g["cost_usd_known"], 4)
    return {"templates": groups, "saver": saver, "days": days}
