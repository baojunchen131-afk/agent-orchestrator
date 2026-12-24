"""主控批量 DAG 调度：schedule_tasks 校验整批节点后按依赖、优先级和 FIFO 派发。

状态持久化在主控任务目录的 schedule.json，派发统一走 hub.delegate(source="mcp")，
归属、预算、隔离和并发限制由派发入口保障。调度只在主控的 MCP 调用内推进，
不启动脱离主控的后台进程；主控需要空参续调直到 done=true。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from . import agents, hub, routing
from .config import _atomic_write
from .infrastructure.locking import exclusive_lock
from .tasks import ownership
from .tasks import query
from .tasks import repository

SCHEDULE = "schedule.json"
LOCK = ".schedule.lock"
POLL_S = 2.0
MAX_NODES = 50
WORKERS = ("auto", "random", "kiro-worker", "dsh", "codex", "workbuddy", "claude", "claude-bailian")
STATUSES = ("queued", "running", "succeeded", "failed", "blocked")
TERMINAL = ("succeeded", "failed", "blocked")
FIELDS = ("id", "prompt", "worker", "depends_on", "priority", "isolate")
PUBLIC = ("id", "prompt", "priority", "depends_on", "status", "task_id", "error")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# 容量或共享工作区暂时不可用：保持排队，等运行中的任务结束后补位
TRANSIENT = ("已达上限", "正由", "混用", "请等", "并行子任务数", "主控正在退出", "主控已请求取消", "父任务已结束")
# 数值上限为 0 的容量或预算永远不会空出，按永久错误处理
ZERO_LIMIT = re.compile(r"(?:上限|限额)\s*0(?!\d)")
HISTORY = 20  # 保留最近成功批次的请求记录，供重放识别
CONTINUE_HINT = "调度未结束：请继续空参调用 schedule_tasks() 直到 done=true，期间不要重复派发这些节点"


@contextmanager
def _locked(directory: Path):
    with exclusive_lock(Path(directory) / LOCK, mode="w"):
        yield


def _load(directory: Path) -> dict | None:
    path = Path(directory) / SCHEDULE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise hub.HubError(f"调度记录损坏，请主控核对: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise hub.HubError("调度记录损坏，请主控核对")
    return data


def _save(directory: Path, data: dict) -> None:
    _atomic_write(Path(directory) / SCHEDULE, json.dumps(data, ensure_ascii=False, indent=2))


def _public(nodes: list[dict]) -> dict:
    return {"nodes": [{k: n.get(k) for k in PUBLIC} for n in nodes]}


def view(directory: Path) -> dict:
    """{nodes:[{id,prompt,priority,depends_on,status,task_id,error}]}；无队列返回 {nodes:[]}。"""
    data = _load(directory)
    return _public(data["nodes"]) if data else {"nodes": []}


def incomplete(directory: Path) -> list[str]:
    """未成功节点的 id 列表（含排队、运行、失败、阻塞）。"""
    data = _load(directory)
    return [n["id"] for n in data["nodes"] if n.get("status") != "succeeded"] if data else []


def prioritize(settings, owner: str, node_id: str, priority: int) -> dict:
    """锁内调整排队节点的优先级，运行中或已结束的节点不可改。返回 view。"""
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise hub.HubError("priority 必须是整数")
    directory = hub.task_path(owner, settings)
    with _locked(directory):
        _check_running(directory)
        data = _load(directory)
        node = next((n for n in (data or {}).get("nodes", []) if n.get("id") == node_id), None)
        if node is None:
            raise hub.HubError(f"调度节点不存在: {node_id}")
        if node.get("status") != "queued" or node.get("dispatching_at"):
            raise hub.HubError("只能调整排队中的节点")
        node["priority"] = priority
        _save(directory, data)
        return _public(data["nodes"])


def validate(tasks) -> list[dict]:
    """完整校验整批节点（字段、重复、缺失依赖、环），任何问题都不派发。"""
    if not isinstance(tasks, list) or not tasks:
        raise hub.HubError("tasks 必须是非空列表")
    if len(tasks) > MAX_NODES:
        raise hub.HubError(f"单批最多 {MAX_NODES} 个节点")
    nodes = []
    for seq, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise hub.HubError("每个节点必须是对象")
        unknown = set(task) - set(FIELDS)
        if unknown:
            raise hub.HubError(f"节点含未知字段: {', '.join(sorted(map(str, unknown)))}")
        node_id, prompt = task.get("id"), task.get("prompt")
        if not isinstance(node_id, str) or not ID_RE.match(node_id):
            raise hub.HubError(f"节点 id 无效: {node_id!r}（字母数字开头，可含 _ . -，最长 64）")
        if not isinstance(prompt, str) or not prompt.strip():
            raise hub.HubError(f"节点 {node_id} 的 prompt 不能为空")
        worker = task.get("worker", "auto")
        allowed = WORKERS + tuple(n for n in agents.names() if n not in WORKERS)
        if worker not in allowed:
            raise hub.HubError(f"节点 {node_id} 的 worker 无效，可选: {', '.join(allowed)}")
        deps = task.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps) or len(set(deps)) != len(deps):
            raise hub.HubError(f"节点 {node_id} 的 depends_on 必须是不重复的批内 id 列表")
        priority = task.get("priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise hub.HubError(f"节点 {node_id} 的 priority 必须是整数")
        isolate = task.get("isolate", False)
        if not isinstance(isolate, bool):
            raise hub.HubError(f"节点 {node_id} 的 isolate 必须是布尔值")
        nodes.append({"id": node_id, "prompt": prompt, "worker": worker, "depends_on": deps, "priority": priority,
                      "isolate": isolate, "seq": seq, "status": "queued", "task_id": None, "error": None})
    ids = [n["id"] for n in nodes]
    if len(set(ids)) != len(ids):
        raise hub.HubError("节点 id 重复")
    for node in nodes:
        missing = [d for d in node["depends_on"] if d not in ids]
        if missing:
            raise hub.HubError(f"节点 {node['id']} 依赖的节点不在本批: {', '.join(missing)}")
    indegree = {n["id"]: len(n["depends_on"]) for n in nodes}
    ready = [i for i, d in indegree.items() if d == 0]
    while ready:
        done = ready.pop()
        for node in nodes:
            if done in node["depends_on"]:
                indegree[node["id"]] -= 1
                if indegree[node["id"]] == 0:
                    ready.append(node["id"])
    cyclic = sorted(i for i, d in indegree.items() if d)
    if cyclic:
        raise hub.HubError(f"依赖成环，不能派发: {', '.join(cyclic)}")
    return nodes


def _request(nodes: list[dict]) -> str:
    spec = sorted(({k: n[k] for k in FIELDS} for n in nodes), key=lambda n: n["id"])
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _lead(settings) -> tuple[str, Path, dict]:
    owner = os.environ.get(hub.PARENT_ENV, "")
    if not owner or not repository.TASK_ID_RE.match(owner):
        raise hub.HubError("仅运行中的主控可以调度")
    directory = hub.task_path(owner, settings)
    meta = ownership.safe_meta(directory)
    if not routing.lead(meta) or meta.get("parent_id") or not meta.get("cwd"):
        raise hub.HubError("仅运行中的主控可以调度")
    return owner, directory, meta


def _check_running(directory: Path) -> None:
    if (query.status(directory)["status"] != "running"
            or any((directory / name).exists() for name in ("cancel_requested", "closing", "validating"))):
        raise hub.HubError("主控已退出或开始收尾，停止调度")


def _transient(message: str) -> bool:
    return any(word in message for word in TRANSIENT) and not ZERO_LIMIT.search(message)


def _key(owner: str, data: dict, node: dict) -> str:
    """批次 + 节点的稳定唯一键，写入子任务 meta.schedule_key，恢复时只认它。"""
    return f"{owner}:{data['batch']}:{node['id']}"


def _refresh(node: dict, settings) -> None:
    try:
        from .worker_fallback import replacement
        result = query.status(hub.task_path(node["task_id"], settings))
        new_id = replacement(node["task_id"], result, settings)
        if new_id:
            node.update(task_id=new_id, status="running", error=None)
            return
    except hub.HubError as exc:
        node.update(status="failed", error=str(exc))
        return
    state = result.get("status")
    if state == "running":
        return
    if state == "succeeded" and not result.get("blocked_by_issue") and not result.get("needs_human"):
        node.update(status="succeeded", error=None)
    else:
        reason = result.get("error") or ("待人工决策" if result.get("needs_human") else "")
        node.update(status="failed", error=f"子任务 {state}" + (f"：{reason}" if reason else ""))


def _recover(node: dict, key: str, owner: str, claimed: set, settings) -> None:
    """上次派发中途中断：只按精确的 schedule_key 认领已创建的子任务；找不到则保持排队重新派发。"""
    node.pop("dispatching_at")
    matches = sorted(task_id for task_id, meta in hub.owned_children(owner, hub.tasks_dir(settings)).items()
                     if meta.get("schedule_key") == key)
    if len(matches) > 1 or (matches and matches[0] in claimed):
        node.update(status="failed", error=f"调度键 {key} 对应多个子任务，请主控核对: {', '.join(matches)}")
    elif matches:
        node.update(task_id=matches[0], status="running", error=None)
        claimed.add(matches[0])


def _block(nodes: dict) -> bool:
    changed = False
    for node in nodes.values():
        if node["status"] != "queued":
            continue
        bad = [d for d in node["depends_on"] if nodes[d]["status"] in ("failed", "blocked")]
        if bad:
            node.update(status="blocked", error=f"依赖节点 {', '.join(bad)} 未成功")
            changed = True
    return changed


def tick(settings, owner: str, directory: Path, cwd: str) -> dict:
    """锁内推进一轮：同步子任务状态、传播阻塞、按优先级再 FIFO 补位。"""
    with _locked(directory):
        _check_running(directory)
        data = _load(directory)
        if not data:
            raise hub.HubError("没有调度记录，请先传 tasks")
        if not data.get("batch"):
            if any(n.get("dispatching_at") is not None for n in data["nodes"]):
                raise hub.HubError("旧调度记录缺少批次键且有中断的派发，无法确认是否已派发，请主控核对")
            data["batch"] = secrets.token_hex(8)
        nodes = {n["id"]: n for n in data["nodes"]}
        claimed = {n["task_id"] for n in nodes.values() if n.get("task_id")}
        for node in nodes.values():
            if node.get("dispatching_at") is not None:
                _recover(node, _key(owner, data, node), owner, claimed, settings)
            if node["status"] == "running" and node.get("task_id"):
                _refresh(node, settings)
        _block(nodes)
        _save(directory, data)
        while True:
            ready = sorted((n for n in nodes.values() if n["status"] == "queued"
                            and all(nodes[d]["status"] == "succeeded" for d in n["depends_on"])),
                           key=lambda n: (-n["priority"], n["seq"]))
            if not ready:
                break
            node = ready[0]
            node["dispatching_at"] = time.time()
            _save(directory, data)
            try:
                started = hub.delegate(node["worker"], node["prompt"], cwd, None, settings, source="mcp",
                                       isolate=node["isolate"],
                                       depends_on=[nodes[d]["task_id"] for d in node["depends_on"]] or None,
                                       schedule_key=_key(owner, data, node))
            except hub.HubError as exc:
                node.pop("dispatching_at", None)
                if _transient(str(exc)):
                    node["error"] = f"等待补位：{exc}"
                    _save(directory, data)
                    break  # 不越过高优先级节点，也不抢占运行中的工作
                node.update(status="failed", error=str(exc))
                _block(nodes)
                _save(directory, data)
                continue
            node.pop("dispatching_at", None)
            node.update(status="running", task_id=started["task_id"], error=None)
            _save(directory, data)
        return data


def _report(data: dict, timed_out: bool, replay: bool = False) -> dict:
    nodes = data["nodes"]
    counts = {s: sum(1 for n in nodes if n["status"] == s) for s in STATUSES}
    done = all(n["status"] in TERMINAL for n in nodes)
    hint = (CONTINUE_HINT if not done else
            "调度已结束" + ("；失败或阻塞的节点需主控处理" if counts["failed"] or counts["blocked"] else ""))
    if replay:
        hint = "该批次此前已全部成功，未重新派发"
    return {"done": done, "timed_out": timed_out and not done, "counts": counts, **_public(nodes), "hint": hint}


async def schedule(settings, tasks=None, wait_s: int = 30) -> dict:
    """提交（或空参续调）一批 DAG 节点，轮询补位直到全部结束或 wait_s 超时。"""
    if not isinstance(wait_s, int) or isinstance(wait_s, bool):
        raise hub.HubError("wait_s 必须是整数")
    wait_s = max(0, min(wait_s, hub.MAX_WAIT_S))
    owner, directory, meta = _lead(settings)
    nodes = validate(tasks) if tasks is not None else None
    with _locked(directory):
        _check_running(directory)
        existing = _load(directory)
        if nodes is not None:
            request = _request(nodes)
            history = (existing or {}).get("history", [])
            if existing and existing.get("request") == request:
                pass  # 重复提交同一批：按续调处理，不重复派发
            elif any(h.get("request") == request for h in history):
                old = next(h for h in reversed(history) if h.get("request") == request)
                return _report(old, False, replay=True)  # 已成功的旧批次重放：不再派发
            elif existing and any(n.get("status") not in TERMINAL for n in existing["nodes"]):
                raise hub.HubError("已有未结束的调度，请先空参续调至结束")
            elif existing and any(n.get("status") != "succeeded" for n in existing["nodes"]):
                bad = ", ".join(n["id"] for n in existing["nodes"] if n.get("status") != "succeeded")
                raise hub.HubError(f"上一批有失败或阻塞的节点（{bad}），不能用新批次覆盖，需主控处理并在验收中说明")
            else:
                if existing:  # 上一批全部成功：归档请求记录和节点结果，供重放识别
                    done = {k: existing.get(k) for k in ("batch", "request", "created_at", "nodes")}
                    history = [*history, done][-HISTORY:]
                _save(directory, {"batch": secrets.token_hex(8), "request": request, "created_at": time.time(),
                                  "nodes": nodes, "history": history})
        elif not existing:
            raise hub.HubError("没有调度记录，请先传 tasks")
    deadline = time.monotonic() + wait_s
    while True:
        data = tick(settings, owner, directory, meta["cwd"])
        report = _report(data, False)
        remaining = deadline - time.monotonic()
        if report["done"] or remaining <= 0:
            return _report(data, not report["done"])
        await asyncio.sleep(min(POLL_S, remaining))
