"""自动巡检：主控任务的 Runner 在等待主控进程时定期做确定性的本地检查。

- 只读任务记录和日志大小，不调用模型、不杀进程、不派发任务。
- 检查存活（子任务丢失、超时后仍在运行）、日志进展、反复失败和任务链停滞。
- 发现异常或里程碑时，把提示排进队列；主控（AI 监工）下次调用 wait_task / get_task 时
  随结果一起拿到，不额外启动模型。
- 状态按主控链存放在 Hub 私有任务目录 <tasks>/<chain>/patrol/patrol.json，原子写入、文件锁互斥，
  续跑和重启复用同一份状态（去重和冷却跨轮次生效）。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..plan import _atomic_write, _backup, _locked

VERSION = 1
PATROL_DIR = "patrol"
MAX_EVENTS = 200
VIEW_EVENTS = 50
FAILED = ("failed", "timeout", "lost")
OVERDUE_GRACE_S = 60  # 子任务超过自身超时这么久仍在运行，说明它的 Runner 没能按时收尾
NOTIFY_LIMIT = 20

DEFAULTS = {"interval_s": 60, "stall_s": 600, "fail_threshold": 3, "cooldown_s": 600, "notify": True}

KIND_CN = {
    "log_stalled": "日志长时间没有进展", "stalled": "任务链停滞", "lost": "子任务 Runner 丢失",
    "overdue": "子任务超时后仍在运行", "repeated_failures": "子任务反复失败",
    "child_finished": "子任务结束", "all_children_done": "子任务全部结束",
    "lead_exited": "主控进程已退出", "recovered": "已恢复", "round_started": "开始巡检", "stopped": "停止巡检",
}


def config_of(settings) -> dict:
    """派发时记进主控 meta，Runner 按这份配置巡检；interval_s 为 0 表示关闭。"""
    return {"interval_s": int(settings.patrol_interval_s), "stall_s": int(settings.patrol_stall_s),
            "fail_threshold": int(settings.patrol_fail_threshold), "cooldown_s": int(settings.patrol_cooldown_s),
            "notify": bool(settings.patrol_notify)}


def _config(cfg: dict | None) -> dict:
    out = dict(DEFAULTS)
    for key, value in (cfg or {}).items():
        if key in out and isinstance(value, type(out[key])) and not (isinstance(value, bool) and key != "notify"):
            out[key] = value
    return out


def _chain(root: Path, lead_id: str) -> str:
    from ..tasks.query import safe_meta as _safe_meta
    return _safe_meta(root / lead_id).get("agent_root") or lead_id


def _folder(root: Path, chain: str) -> Path:
    from ..tasks.repository import TASK_ID_RE
    if not TASK_ID_RE.match(chain or "") or not (root / chain / "meta.json").is_file():
        raise ValueError(f"非法的主控链：{chain}")
    return root / chain / PATROL_DIR


def _fresh(chain: str) -> dict:
    return {"version": VERSION, "chain": chain, "lead": None, "config": dict(DEFAULTS), "started_at": None,
            "stopped_at": None, "stop_reason": None, "last_tick": None, "ticks": 0, "seq": 0, "delivered_seq": 0,
            "tasks": {}, "open": {}, "notified": {}, "last_progress_at": None, "last_check": None,
            "events": [], "recovered": []}


def _valid(data, chain: str) -> bool:
    if not isinstance(data, dict) or data.get("version") != VERSION or data.get("chain") != chain:
        return False
    shapes = {"tasks": dict, "open": dict, "notified": dict, "events": list, "recovered": list,
              "seq": int, "delivered_seq": int, "ticks": int, "config": dict}
    if not all(isinstance(data.get(k), t) for k, t in shapes.items()):
        return False
    for field in ("started_at", "stopped_at", "last_tick", "last_progress_at"):
        if field not in data:
            return False
        value = data[field]
        if value is not None and (type(value) not in (int, float) or not 0 <= value < 253402300800):
            return False
    return True


def _load(folder: Path, chain: str) -> dict:
    path = folder / "patrol.json"
    if not path.exists():
        return _fresh(chain)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if _valid(data, chain):
        return data
    # 损坏的文件改名保留，按任务记录重建并立即落盘：无论先碰到的是 view、notices 还是 tick，
    # 备份记录和停止状态都不会丢，已停止的主控也仍能在详情页看到巡检卡片
    state = _rebuild(folder.parent.parent, chain)
    state["recovered"].append({"at": time.time(), "backup": _backup(path, "patrol.json") or None})
    _save(folder, state)
    return state


def _rebuild(root: Path, chain: str) -> dict:
    """从任务记录恢复链上最近一轮主控及其结束状态；冷却和去重历史随损坏文件丢失，无法恢复。"""
    from ..tasks.query import safe_meta as _safe_meta, status as _status
    from ..routing import lead
    state = _fresh(chain)
    rounds = [(m.get("created_at") or 0, d.name, m) for d in root.iterdir() if d.is_dir()
              for m in [_safe_meta(d)] if lead(m) and (m.get("agent_root") or d.name) == chain]
    if not rounds:
        return state
    _, latest, meta = max(rounds)
    state.update(lead=latest, config=_config(meta.get("patrol")))
    stopped = _stopped_by_lead(root / latest)
    if stopped in ("finished", "cancelled"):
        result = _status(root / latest)
        state.update(stopped_at=result.get("finished_at") or time.time(),
                     stop_reason=result.get("status") if stopped == "finished" else "cancelled")
    return state


def _save(folder: Path, state: dict) -> None:
    state["events"] = state["events"][-MAX_EVENTS:]
    state["recovered"] = state["recovered"][-10:]
    _atomic_write(folder / "patrol.json", json.dumps(state, ensure_ascii=False, indent=2))


def _event(state: dict, now: float, kind: str, message: str, *, key: str | None = None, task_id: str | None = None,
           level: str = "info", evidence: dict | None = None, notify: bool = False, suppressed: bool = False) -> dict:
    state["seq"] += 1
    event = {"seq": state["seq"], "at": now, "kind": kind, "level": level, "key": key, "task_id": task_id,
             "lead": state.get("lead"), "message": message, "evidence": evidence or {},
             "notify": bool(notify and state["config"].get("notify", True)), "suppressed": suppressed}
    state["events"].append(event)
    return event


def _log_bytes(task_dir: Path) -> int:
    total = 0
    for name in ("stdout.log", "stderr.log"):
        try:
            total += (task_dir / name).stat().st_size
        except OSError:
            pass
    return total


def _children(root: Path, chain: str, lead_id: str) -> dict[str, dict]:
    """链上派发过的子任务（各轮主控派发的，含已接管的），按 budget_root 归属，旧记录按 parent_id。"""
    from ..tasks.query import safe_meta as _safe_meta
    from ..plan import chain_of
    found = {}
    for folder in root.iterdir():
        if not folder.is_dir() or folder.name in (lead_id, chain):
            continue
        meta = _safe_meta(folder)
        if not meta.get("parent_id") or meta.get("review_of"):
            continue
        parents = None
        if not meta.get("budget_root"):
            parent = meta["parent_id"]
            parents = {parent: _safe_meta(root / parent)}
        if chain_of(meta, folder.name, parents) == chain:
            found[folder.name] = meta
    return found


def _stopped_by_lead(lead_dir: Path) -> str | None:
    for name, reason in (("result.json", "finished"), ("cancel_requested", "cancelled"), ("closing", "closing")):
        if (lead_dir / name).exists():
            return reason
    return None


def tick(root: Path, lead_id: str, cfg: dict | None = None, now: float | None = None,
         lead_alive: bool = True) -> dict | None:
    """执行一次巡检；未到间隔、已停止或主控已在收尾时返回 None。返回本次检查记录。

    在链的文件锁内判断是否到期，多个进程同时调用时同一间隔只有一个真正执行。
    """
    from ..tasks.query import status as _status
    now = time.time() if now is None else now
    config = _config(cfg)
    if config["interval_s"] <= 0:
        return None
    chain = _chain(root, lead_id)
    folder = _folder(root, chain)
    with _locked(folder):
        if _stopped_by_lead(root / lead_id):
            return None
        state = _load(folder, chain)
        if state["lead"] == lead_id and state["stopped_at"]:
            return None
        if state["lead"] != lead_id:
            previous = state["lead"]
            state.update(lead=lead_id, config=config, started_at=now, stopped_at=None, stop_reason=None,
                         last_tick=None, last_progress_at=now)
            state["open"] = {k: v for k, v in state["open"].items() if v.get("task_id") != previous}
            _event(state, now, "round_started", f"主控 {lead_id} 开始巡检" + (f"，沿用 {previous} 的巡检状态" if previous else ""),
                   task_id=lead_id, evidence={"previous": previous, "config": config})
        state["config"] = config
        if state["last_tick"] is not None and now - state["last_tick"] < config["interval_s"]:
            return None

        children = _children(root, chain, lead_id)
        snapshot, findings, progressed, finished = [], {}, False, False
        baseline = state["ticks"] == 0
        for tid, meta in [(lead_id, None), *sorted(children.items())]:
            task_dir = root / tid
            state_info = _status(task_dir) if meta is not None else {"status": "running" if lead_alive else "exited"}
            status = state_info["status"]
            size = _log_bytes(task_dir)
            prev = state["tasks"].get(tid)
            if prev is None:
                # 首次巡检只建立基线；之后新出现的子任务算进展，出现时已结束的也记为里程碑
                prev = state["tasks"][tid] = {"status": "running" if not baseline and meta is not None else status,
                                              "log_bytes": size, "last_growth_at": now, "first_seen": now}
                progressed = progressed or (meta is not None and not baseline)
            if size != prev["log_bytes"]:
                prev["log_bytes"], prev["last_growth_at"], progressed = size, now, True
            if meta is not None and prev["status"] != status:
                if prev["status"] == "running":
                    progressed = finished = True
                    _event(state, now, "child_finished", f"子任务 {tid} 结束：{status}", key=f"child_finished:{tid}",
                           task_id=tid, level="milestone", notify=True,
                           evidence={"status": status, "worker": meta.get("worker"), "optional": bool(meta.get("optional"))})
            prev["status"] = status
            quiet = round(now - prev["last_growth_at"], 1)
            snapshot.append({"task_id": tid, "role": "lead" if meta is None else "child", "status": status,
                             "log_bytes": size, "quiet_s": quiet})
            evidence = {"task_id": tid, "log_bytes": size, "quiet_s": quiet, "threshold_s": config["stall_s"]}
            if status == "running" and quiet >= config["stall_s"]:
                findings[f"log_stalled:{tid}"] = ("log_stalled", tid, f"{tid} 的日志 {int(quiet)} 秒没有增长", evidence, None)
            if meta is None and not lead_alive:
                findings[f"lead_exited:{tid}"] = ("lead_exited", tid, f"主控 {tid} 的进程已退出", {"task_id": tid}, "once")
            if meta is not None and status == "running":
                deadline = (meta.get("created_at") or now) + (meta.get("timeout_s") or 0)
                resumes = state_info.get("resumes")
                if isinstance(resumes, list) and resumes and isinstance(resumes[-1], dict):
                    latest = resumes[-1]
                    if latest.get("kind") == "timeout" and isinstance(latest.get("deadline"), (int, float)):
                        deadline = latest["deadline"]
                limit = deadline + OVERDUE_GRACE_S
                if now > limit:
                    findings[f"overdue:{tid}"] = ("overdue", tid, f"子任务 {tid} 已超过超时 {meta.get('timeout_s')} 秒仍在运行",
                                                  {"task_id": tid, "timeout_s": meta.get("timeout_s"),
                                                   "over_s": round(now - limit + OVERDUE_GRACE_S, 1)}, None)
            if meta is not None and status == "lost":
                findings[f"lost:{tid}"] = ("lost", tid, f"子任务 {tid} 的 Runner 已退出但没有写结果",
                                           {"task_id": tid, "status": status}, "once")

        failed = sorted(tid for tid in children if state["tasks"][tid]["status"] in FAILED)
        if len(failed) >= config["fail_threshold"]:
            findings["repeated_failures"] = ("repeated_failures", None, f"已有 {len(failed)} 个子任务失败、超时或丢失",
                                             {"failed": failed, "threshold": config["fail_threshold"]}, len(failed))
        running = [tid for tid in children if state["tasks"][tid]["status"] == "running"]
        if children and finished and not running:
            _event(state, now, "all_children_done", f"{len(children)} 个子任务都已结束，等待主控整合",
                   key="all_children_done", level="milestone", notify=True,
                   evidence={"children": {tid: state["tasks"][tid]["status"] for tid in sorted(children)}})
        if progressed or state["last_progress_at"] is None:
            state["last_progress_at"] = now
        idle = round(now - state["last_progress_at"], 1)
        if running and idle >= config["stall_s"]:
            findings["stalled"] = ("stalled", None, f"任务链 {int(idle)} 秒没有任何日志增长或状态变化",
                                   {"idle_s": idle, "running": running, "threshold_s": config["stall_s"]}, None)
        _apply(state, findings, now, config)
        state["ticks"] += 1
        state["last_tick"] = now
        state["last_check"] = {"at": now, "lead": lead_id, "lead_alive": lead_alive, "tasks": snapshot,
                               "findings": sorted(findings), "idle_s": idle}
        _save(folder, state)
        return state["last_check"]


def _apply(state: dict, findings: dict, now: float, config: dict) -> None:
    """去重和冷却：同一异常持续存在时只在冷却期后提醒一次；fingerprint 不为 None 的只在内容变化时提醒。"""
    cooldown = config["cooldown_s"]
    for key, (kind, tid, message, evidence, fingerprint) in findings.items():
        entry = state["open"].get(key)
        if entry is None:
            last = state["notified"].get(key)
            suppressed = last is not None and now - last < cooldown
            _event(state, now, kind, message, key=key, task_id=tid, level="anomaly", evidence=evidence,
                   notify=not suppressed, suppressed=suppressed)
            if not suppressed:
                state["notified"][key] = last = now
            state["open"][key] = {"kind": kind, "task_id": tid, "since": now, "last_notified": last, "count": 1,
                                  "fingerprint": fingerprint, "message": message, "evidence": evidence}
            continue
        entry.update(message=message, evidence=evidence)
        changed = fingerprint != entry.get("fingerprint")
        due = entry.get("last_notified") is None or now - entry["last_notified"] >= cooldown
        if due and (changed if fingerprint is not None else True) and fingerprint != "once":
            entry["count"] += 1
            _event(state, now, kind, message + f"（第 {entry['count']} 次提醒）", key=key, task_id=tid,
                   level="anomaly", evidence=evidence, notify=True)
            entry["last_notified"] = state["notified"][key] = now
            entry["fingerprint"] = fingerprint
    for key in [k for k in state["open"] if k not in findings]:
        entry = state["open"].pop(key)
        _event(state, now, "recovered", f"{KIND_CN.get(entry['kind'], entry['kind'])}已恢复：{entry.get('task_id') or '任务链'}",
               key=key, task_id=entry.get("task_id"), level="recovered",
               evidence={"since": entry["since"], "lasted_s": round(now - entry["since"], 1)})


def stop(root: Path, lead_id: str, reason: str, now: float | None = None) -> None:
    """主控结束（完成、失败、超时、取消）后停止巡检；之后的 tick 不再执行。"""
    now = time.time() if now is None else now
    chain = _chain(root, lead_id)
    folder = _folder(root, chain)
    if not (folder / "patrol.json").exists():
        return  # 没巡检过（关闭或运行太短）的链不建状态文件
    with _locked(folder):
        state = _load(folder, chain)
        if state["lead"] != lead_id or state["stopped_at"]:
            return
        state.update(stopped_at=now, stop_reason=reason)
        # 主控自身的异常随本轮结束；子任务的保留到下一轮重新判断，避免续跑后重复提醒
        for key in [k for k, v in state["open"].items() if v.get("task_id") == lead_id]:
            state["open"].pop(key)
        _event(state, now, "stopped", f"主控 {lead_id} 已结束（{reason}），停止巡检", task_id=lead_id,
               evidence={"reason": reason, "ticks": state["ticks"]})
        _save(folder, state)


def notices(root: Path, owner: str, limit: int = NOTIFY_LIMIT) -> list[dict]:
    """取出还没交给当前主控的异常和里程碑提示（只交付一次）。不是当前巡检主控时不消费。"""
    chain = _chain(root, owner)
    folder = _folder(root, chain)
    if not (folder / "patrol.json").exists():
        return []
    with _locked(folder):
        state = _load(folder, chain)
        if state["lead"] != owner:
            return []
        pending = [e for e in state["events"] if e["notify"] and e["seq"] > state["delivered_seq"]]
        if not pending and state["delivered_seq"] >= state["seq"]:
            return []
        if limit <= 0:
            return []
        batch = pending[:limit]
        state["delivered_seq"] = batch[-1]["seq"] if len(pending) > limit else state["seq"]
        _save(folder, state)
    return [{"at": e["at"], "kind": e["kind"], "level": e["level"], "task_id": e["task_id"], "message": e["message"]}
            for e in batch]


def view(root: Path, chain: str) -> dict | None:
    """详情 API 用：配置、最近一次检查的证据、未恢复的异常和最近的事件。"""
    folder = _folder(root, chain)
    path = folder / "patrol.json"
    if not path.exists():
        return None
    # 只读：不取锁、不备份、不落盘。原子替换保证读到完整的一版；损坏时按任务记录在内存中重建
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        state = None
    damaged = not _valid(state, chain)
    if damaged:
        state = _rebuild(folder.parent.parent, chain)
    cfg = state["config"]
    next_due = None
    if state["last_tick"] is not None and not state["stopped_at"]:
        next_due = state["last_tick"] + cfg.get("interval_s", DEFAULTS["interval_s"])
    return {"lead": state.get("lead"), "config": cfg, "started_at": state["started_at"], "stopped_at": state["stopped_at"],
            "stop_reason": state["stop_reason"], "ticks": state["ticks"], "last_tick": state["last_tick"],
            "next_due": next_due, "last_check": state.get("last_check"),
            "open": [{"key": k, **v} for k, v in sorted(state["open"].items())],
            "events": state["events"][-VIEW_EVENTS:][::-1], "recovered": state["recovered"],
            **({"damaged": True} if damaged else {})}
