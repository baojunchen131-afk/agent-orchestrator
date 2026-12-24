"""任务链预算：settings.home/budgets.json 的默认值与项目覆盖，根主控派发时快照。"""
import json
import time
from pathlib import Path


KEYS = ("max_parallel", "max_children", "max_per_worker", "max_duration_s", "max_autofix")
ECONOMY = {"max_children": 2, "max_autofix": 1}  # 节省模式在配置之上再收紧
NAMES = {"max_parallel": "并行子任务数", "max_children": "子任务总次数", "max_per_worker": "{} 派发数",
         "max_duration_s": "整链耗时（秒）", "max_autofix": "自动返工次数"}
OPTIONS = "已停止新增开销。可选：主控自行完成剩余工作；等待运行中的子任务结束；或结束本任务，按新限额重新派发（续跑不重置限额）"


def _limit(value, where):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"budgets.json {where} 应为非负整数或 null")
    return value


def _section(cfg, where):
    if not isinstance(cfg, dict) or set(cfg) - set(KEYS):
        raise ValueError(f"budgets.json {where} 只能包含 {', '.join(KEYS)}")
    out = {}
    for key, value in cfg.items():
        if key == "max_per_worker":
            if not isinstance(value, dict):
                raise ValueError(f"budgets.json {where}.max_per_worker 应为对象")
            from ..agents import names
            known = names()
            unknown = sorted(set(value) - set(known))
            if unknown:  # 拼错的名称不会匹配任何派发，静默忽略等于没设限
                raise ValueError(f"budgets.json {where}.max_per_worker 有未知 Worker: {', '.join(unknown)}，"
                                 f"可选值: {', '.join(known)}")
            out[key] = {w: _limit(v, f"{where}.max_per_worker.{w}") for w, v in value.items()}
        else:
            out[key] = _limit(value, f"{where}.{key}")
    return out


def validate(data) -> dict:
    """严格校验整个 budgets.json：default 与全部项目覆盖（键必须是规范的绝对路径）。"""
    if not isinstance(data, dict) or set(data) - {"default", "projects"} or not isinstance(data.get("projects", {}), dict):
        raise ValueError("budgets.json 只能包含 default 和 projects")
    _section(data.get("default", {}), "default")
    for project, cfg in data.get("projects", {}).items():
        path = Path(project)
        if not path.is_absolute() or str(path) != project or ".." in path.parts:
            raise ValueError(f"budgets.json projects 的键必须是规范的绝对路径: {project}")
        _section(cfg, f"projects[{project}]")
    return data


def snapshot(home: Path, project: Path, started_at: float | None = None) -> dict:
    """读取默认 + 项目覆盖（项目里的 null 表示取消该项限制）。文件缺失时不限，格式错误时拒绝派发。"""
    path = home / "budgets.json"
    limits = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) - {"default", "projects"} or not isinstance(data.get("projects", {}), dict):
            raise ValueError("budgets.json 只能包含 default 和 projects")
        limits = _section(data.get("default", {}), "default")
        override = _section(data.get("projects", {}).get(str(project), {}), f"projects[{project}]")
        workers = {**limits.get("max_per_worker", {}), **override.pop("max_per_worker", {})}
        limits.update(override)
        if workers:
            limits["max_per_worker"] = workers
    limits = {k: v for k, v in limits.items() if v is not None}
    if "max_per_worker" in limits:
        limits["max_per_worker"] = {w: v for w, v in limits["max_per_worker"].items() if v is not None}
    return {"limits": limits, "started_at": started_at or time.time()}


def effective(budget: dict | None, economy: bool) -> dict:
    limits = dict((budget or {}).get("limits") or {})
    if economy:
        for key, cap in ECONOMY.items():
            limits[key] = min(limits.get(key, cap), cap)
    return limits


def _stop(name: str, used, limit) -> str:
    return f"预算超限：{name} 已用 {used} / 限额 {limit}，{OPTIONS}"


def usage(children: list[dict], budget: dict | None, autofix: int = 0, now: float | None = None) -> dict:
    """children: [{worker, status}]，未知状态按占用计，不当作已结束。"""
    per_worker = {}
    for child in children:
        per_worker[child.get("worker") or "unknown"] = per_worker.get(child.get("worker") or "unknown", 0) + 1
    started = (budget or {}).get("started_at")
    return {"children": len(children), "per_worker": per_worker, "autofix": autofix,
            "parallel": sum(1 for c in children if c.get("status") not in ("succeeded", "failed", "cancelled", "timeout", "lost")),
            "elapsed_s": round((now or time.time()) - started, 1) if started else None}


def check_dispatch(budget: dict | None, economy: bool, children: list[dict], worker: str) -> None:
    limits, used = effective(budget, economy), usage(children, budget)
    for key in ("max_children", "max_parallel"):
        if key in limits and used[key.removeprefix("max_")] >= limits[key]:
            prefix = "节省模式" if economy and key in ECONOMY and limits[key] == ECONOMY[key] else ""
            raise ValueError(prefix + _stop(NAMES[key], used[key.removeprefix("max_")], limits[key]))
    cap = limits.get("max_per_worker", {}).get(worker)
    if cap is not None and used["per_worker"].get(worker, 0) >= cap:
        raise ValueError(_stop(NAMES["max_per_worker"].format(worker), used["per_worker"].get(worker, 0), cap))
    check_duration(budget, economy)


def check_duration(budget: dict | None, economy: bool, action: str = "派发") -> None:
    """续跑、决策续跑、接管、新子任务、自动返工、独立审查前调用；只拦截新增，不影响已启动的任务。"""
    limit = effective(budget, economy).get("max_duration_s")
    if limit is not None:
        elapsed = usage([], budget)["elapsed_s"]
        if elapsed is None or elapsed >= limit:  # 缺少起点时不当作未超限
            raise ValueError(f"整链已超时，拒绝{action}（已启动的任务继续运行）。"
                             + _stop(NAMES["max_duration_s"], elapsed if elapsed is not None else "未知", limit))


def check_autofix(budget: dict | None, economy: bool, dispatched: int) -> None:
    """dispatched：整条任务链已实际派出的自动返工次数（不看 fix_round，手动续跑会把它归零）。"""
    limit = effective(budget, economy).get("max_autofix")
    if limit is not None and dispatched >= limit:
        raise ValueError(_stop(NAMES["max_autofix"], dispatched, limit))
    check_duration(budget, economy, "自动返工")


def view(budget: dict | None, economy: bool, children: list[dict], autofix: int) -> dict:
    return {"limits": effective(budget, economy), "used": usage(children, budget, autofix),
            "snapshot": bool(budget)}
