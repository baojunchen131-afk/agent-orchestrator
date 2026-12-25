"""任务模板与统计。

模板存储在 settings.home/templates.json，只保存对内置模板的字段覆盖（没有该文件时全部用内置值）。
模板只预填派发配置，派发时由 dispatch.normalize 复核提交的配置与模板一致，统计才按模板归属。

字段：name、description、mode（standard / economy / saver）、planner、controller、preferred_worker、reviewer。
economy 为旧格式字段：只写 economy 的旧文件按 economy 推导 mode，保存时两者保持一致。

统计按模板分类计算交付率、失败次数、返工次数和费用。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

MODES = ("standard", "economy", "saver")
MODE_NAMES = {"standard": "标准模式", "economy": "节省模式", "saver": "极致省额"}

# 内置模板。保留历史模板 ID，统计按 ID 归属
TEMPLATES = {
    "daily-coding": {
        "name": "日常编码（推荐）", "mode": "saver", "planner": "none",
        "controller": "kiro", "preferred_worker": "kiro", "reviewer": "claude",
        "description": "Kiro 主控拆解并派发 Kiro 执行，百炼独立终审，不使用 Codex",
    },
    "simple-task": {
        "name": "简单任务", "mode": "economy", "planner": "none",
        "controller": "kiro", "preferred_worker": "kiro", "reviewer": "claude",
        "description": "边界清楚的小任务，最多派发两次子任务",
    },
    "complex-codex-plan": {
        "name": "复杂任务·Codex 规划", "mode": "standard", "planner": "codex",
        "controller": "kiro", "preferred_worker": "auto", "reviewer": "claude",
        "description": "Codex 只读规划，Kiro 监工，自动选择执行者，百炼终审",
    },
    "complex-kiro": {
        "name": "复杂任务·纯 Kiro", "mode": "saver", "planner": "none",
        "controller": "kiro", "preferred_worker": "kiro", "reviewer": "claude",
        "description": "不启用独立规划，Kiro 主控自行拆解并并行派发 Kiro 执行",
    },
    "complex-refactor": {
        "name": "复杂重构", "mode": "standard", "planner": "none",
        "controller": "kiro", "preferred_worker": "codex", "reviewer": "auto",
        "description": "跨文件重构、架构调整等复杂任务",
    },
    "bug-fix": {
        "name": "Bug 修复", "mode": "standard", "planner": "none",
        "controller": "kiro", "preferred_worker": "dsh", "reviewer": "auto",
        "description": "Bug 定位和修复，适合 DSH 批量处理",
    },
    "code-review": {
        "name": "代码审查", "mode": "standard", "planner": "none",
        "controller": "kiro", "preferred_worker": "kiro", "reviewer": "claude",
        "description": "代码审查和质量检查",
    },
    "docs": {
        "name": "文档整理", "mode": "standard", "planner": "none",
        "controller": "kiro", "preferred_worker": "workbuddy", "reviewer": "auto",
        "description": "文档编写、报告生成等",
    },
    "economy": {
        "name": "经济模式", "mode": "economy", "planner": "none",
        "controller": "kiro", "preferred_worker": "dsh", "reviewer": "auto",
        "description": "节省额度，限制子任务数和返工次数",
    },
}
for _t in TEMPLATES.values():
    _t["economy"] = _t["mode"] == "economy"

# 允许更新的模板字段
EDITABLE_FIELDS = {"name", "controller", "preferred_worker", "reviewer", "economy", "description", "mode", "planner"}
VALID_CONTROLLERS = {"kiro", "codex", "claude"}
VALID_WORKERS = {"auto", "random", "kiro", "codex", "dsh", "claude", "workbuddy"}
VALID_REVIEWERS = ("auto", "claude", "codex")
SAVER_ROLES = {"planner": "none", "controller": "kiro", "preferred_worker": "kiro", "reviewer": "claude"}


def default_templates() -> dict:
    """返回默认模板定义。"""
    return {k: dict(v) for k, v in TEMPLATES.items()}


def _with_mode(fields: dict) -> dict:
    """旧格式只有 economy 时按它推导 mode；有 mode 时 economy 跟随 mode。"""
    out = dict(fields)
    if "mode" in out:
        out["economy"] = out["mode"] == "economy"
    elif "economy" in out:
        out["mode"] = "economy" if out["economy"] else "standard"
    return out


def validate_template(t: dict) -> None:
    """合并后的完整模板：取值合法、极致省额的角色锁定、裁判不能与规划者相同。"""
    from .orchestration.stages import PLANNER_CHOICES
    if t.get("mode") not in MODES:
        raise ValueError("执行模式必须是 standard、economy 或 saver")
    if t.get("planner", "none") not in PLANNER_CHOICES:
        raise ValueError("规划者必须是 none、auto、codex 或 claude")
    if t["mode"] == "saver":
        wrong = [k for k, v in SAVER_ROLES.items() if t.get(k, "none" if k == "planner" else None) != v]
        if wrong:
            raise ValueError("极致省额模板必须不启用规划者、Kiro 主控、Kiro 执行、claude-bailian 裁判")
    planner, reviewer = t.get("planner", "none"), t.get("reviewer", "auto")
    if planner not in ("none", "auto") and reviewer == planner:
        raise ValueError("裁判不能与规划者相同（禁止自审）")


def load_templates(home: Path) -> dict:
    """加载模板配置，文件不存在时返回默认模板。无效的覆盖整条忽略，回到内置值。"""
    path = home / "templates.json"
    if not path.exists():
        return default_templates()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default_templates()
        result = default_templates()
        for key, fields in data.items():
            if key not in result:
                continue
            try:
                validate_template_updates(fields)
                merged = {**result[key], **_with_mode(fields)}
                validate_template(merged)
            except ValueError:
                continue
            result[key] = merged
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
    """验证模板更新字段（单个字段的类型和取值）。"""
    if not isinstance(updates, dict) or any(
        not isinstance(v, str) or (k != "description" and not v.strip()) for k, v in updates.items() if k != "economy"
    ):
        raise ValueError("模板字段需为非空文本")
    unknown = set(updates.keys()) - EDITABLE_FIELDS
    if unknown:
        raise ValueError(f"不允许修改的字段: {', '.join(sorted(unknown))}")

    controller = updates.get("controller")
    if controller is not None and controller not in VALID_CONTROLLERS:
        raise ValueError(f"controller 必须是: {', '.join(sorted(VALID_CONTROLLERS))}")

    worker = updates.get("preferred_worker")
    from .agents import names
    valid = VALID_WORKERS | set(names())
    if worker is not None and worker not in valid:
        raise ValueError(f"preferred_worker 必须是: {', '.join(sorted(valid))}")

    reviewer = updates.get("reviewer")
    if reviewer is not None and reviewer not in VALID_REVIEWERS:
        raise ValueError("裁判必须为 auto、claude 或 codex")

    economy = updates.get("economy")
    if "economy" in updates and not isinstance(economy, bool):
        raise ValueError("economy 必须是布尔值")
    if "mode" in updates and updates["mode"] not in MODES:
        raise ValueError("执行模式必须是 standard、economy 或 saver")
    if "mode" in updates and "economy" in updates and updates["economy"] != (updates["mode"] == "economy"):
        raise ValueError("economy 与 mode 冲突")


def dispatch_fields(t: dict) -> dict:
    """模板对应的派发参数（与 /api/tasks 的字段一致）。"""
    controller = t.get("controller", "kiro")
    return {"worker": controller if controller == "kiro" else controller + "-lead",
            "preferred_worker": t.get("preferred_worker", "auto"), "reviewer": t.get("reviewer", "auto"),
            "planner": t.get("planner", "none"), "economy": t["mode"] == "economy", "saver": t["mode"] == "saver"}


def update_template(home: Path, template_id: str, updates: dict) -> dict:
    """更新指定模板的字段。"""
    from .intervention import locked
    with locked(home / "templates.json"):
        templates = load_templates(home)
        if template_id not in templates:
            raise ValueError(f"模板不存在: {template_id}")
        validate_template_updates(updates)
        merged = {**templates[template_id], **_with_mode(updates)}
        validate_template(merged)
        templates[template_id] = merged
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
