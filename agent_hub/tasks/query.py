"""任务查询服务：只读查询，不启动任务或修改记录。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from .. import lifecycle, routing
from ..errors import HubError
from . import ownership, repository

MAX_WAIT_S = 50  # 单次 wait 的上限，避免超过 MCP 客户端的调用超时
LOG_CHUNK = 64 * 1024


def task_path(task_id: str, root: Path) -> Path:
    """返回任务目录，不存在时抛 HubError。"""
    try:
        return repository.task_path(task_id, root)
    except repository.RepositoryError as exc:
        raise HubError(str(exc)) from exc


def status(task_dir: Path, probe=None) -> dict:
    """计算任务状态。"""
    if probe is None:
        probe = repository.pid_alive
    return repository.compute_status(task_dir, probe=probe)


safe_meta = ownership.safe_meta  # 与归属检查共用同一实现


def read_meta(task_dir: Path) -> dict:
    """读取元数据，失败抛异常。"""
    return repository.read_meta(task_dir, strict=True)


def _tail(path: Path, chars: int) -> str:
    """读取文件尾部。"""
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text if len(text) <= chars else "…(前面省略)…\n" + text[-chars:]


def _worker_of(task_dir: Path) -> str:
    """从任务目录名提取 worker。"""
    parts = task_dir.name.split("-")
    return parts[2] if len(parts) == 4 else ""


def _output_session(task_dir: Path, worker: str) -> str:
    """从输出中提取会话 ID。"""
    from ..workers import parse_output
    try:
        stdout = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return str(parse_output(worker, stdout)["extra"].get("session_id") or "")


def _adapter(name):
    """已注册的适配器；旧记录里未知的执行者返回 None，按普通文本处理。"""
    from ..agents import AgentNotRegistered, get
    try:
        return get(name)
    except AgentNotRegistered:
        return None


def _summary(task_dir: Path, probe=None) -> dict | None:
    """生成任务摘要。"""
    try:
        meta = read_meta(task_dir)
    except (OSError, ValueError, RecursionError):
        return None
    st = status(task_dir, probe)
    prompt = meta["prompt"].strip()
    session_id = st.get("kiro_session_id") or meta.get("kiro_session_id") or st.get("session_id")
    adapter = _adapter(meta["worker"])
    if not session_id and adapter is not None and adapter.capabilities.session_ids and st["status"] != "running":
        session_id = _output_session(task_dir, meta["worker"])
    return {
        "delivery": lifecycle.delivery(task_dir, st, lambda d: status(d, probe)) if routing.lead(meta) else None,
        "role": meta.get("role"), "optional": meta.get("optional", False), "retry_of": meta.get("retry_of"),
        "session_id": session_id or "",
        "task_id": task_dir.name, "worker": meta["worker"], "status": st["status"],
        "cwd": meta["cwd"], "prompt": (prompt.splitlines()[0] if prompt else "")[:80],
        "created_at": meta["created_at"], "duration_s": st.get("duration_s"),
        "source": meta.get("source", "mcp"), "parent_id": meta.get("parent_id"), "model": meta.get("model") or "",
        "review_of": meta.get("review_of"), "fix_round": meta.get("fix_round") or 0,
        "needs_human": bool(st.get("needs_human")),
    }


def get(task_id: str, task_dir: Path, root: Path, tail_chars: int = 6000, probe=None) -> dict:
    """获取任务详情。"""
    from ..workers import parse_output
    meta = read_meta(task_dir)
    st = status(task_dir, probe)
    info = {"task_id": task_id, "worker": meta["worker"], "cwd": meta["cwd"], "model": meta.get("model") or "", **st}
    info.update(main_id=meta.get("main_id"), unit_id=meta.get("unit_id"),
                role=meta.get("role", "lead" if routing.lead(meta) else "review" if meta.get("review_of") else "worker"),
                route_reason=meta.get("route_reason"), economy=meta.get("economy", False), saver=meta.get("saver", False),
                preferred_worker=meta.get("preferred_worker", "auto"), requested=meta.get("requested"), reviewer=meta.get("reviewer", "auto"),
                template=meta.get("template"))
    if routing.lead(meta):
        info["delivery"] = lifecycle.delivery(task_dir, info, lambda d: status(d, probe), info)
        info["project"] = meta.get("project", meta["cwd"])
    if meta.get("parent_id"):
        info["parent_id"] = meta["parent_id"]
    if info["status"] == "running":
        info["elapsed_s"] = round(time.time() - meta["created_at"], 1)
        adapter = _adapter(meta["worker"])
        tail = _tail(task_dir / "stdout.log", adapter.live_tail_chars if adapter else 1500)
        info["stdout_tail"] = adapter.live_text(tail) if adapter else tail
        return info
    stdout_file = task_dir / "stdout.log"
    stdout = stdout_file.read_text(encoding="utf-8", errors="replace") if stdout_file.exists() else ""
    parsed = parse_output(meta["worker"], stdout)
    text = parsed["text"]
    info["output"] = text if len(text) <= tail_chars else "…(前面省略)…\n" + text[-tail_chars:]
    info.update(parsed["extra"])
    if info["status"] != "succeeded":
        info["stderr_tail"] = _tail(task_dir / "stderr.log", 3000)
    info["log_dir"] = str(task_dir)
    return info


def detail(task_id: str, task_dir: Path, root: Path, settings, probe=None) -> dict:
    """网页详情页用：完整的 meta + 状态 + 解析后的输出。"""
    from .. import budgets, plan, patrol, review
    meta = read_meta(task_dir)
    info = get(task_id, task_dir, root, tail_chars=200_000, probe=probe)
    owned = ownership.owned_children(task_id, root) if routing.lead(meta) else {}
    children = [s for s in (_summary(root / name, probe) for name in sorted(owned)) if s]
    if routing.lead(meta):
        chain = meta.get("agent_root") or task_id
        spent = {"dispatched": 0, "input": 0, "output": 0, "cached": 0, "usd": 0, "priced": 0, "metered": 0, "unpriced": 0}
        chain_children = []
        planner_id = safe_meta(root / chain).get("planner_id") if repository.TASK_ID_RE.match(chain) else None
        from .. import main_tasks  # 函数内导入：避免 query → main_tasks → plan → query 的模块级环
        rows, records = main_tasks.statistics_snapshot(settings)
        for row in rows:
            if not row["lead_id"]:
                continue
            ids = [a["task_id"] for a in row["attempts"]]
            if task_id in ids and ids.index(task_id) < ids.index(row["lead_id"]):
                info["superseded_by"] = row["lead_id"]
                info["main_delivery"] = row["delivery"]
                break
        for folder, m, res in records:
            if chain not in (m.get("agent_root"), m.get("budget_root"), m.get("review_root")) and folder.name != planner_id:
                continue
            if m.get("budget_root"):
                spent["dispatched"] += 1
                if m["budget_root"] == chain:
                    chain_children.append({"worker": m.get("worker"), "status": res.get("status")})
            usage = res.get("usage") or {}
            if usage:
                spent["metered"] += 1
                for name in ("input", "output", "cached"):
                    spent[name] += usage.get("cached_input_tokens" if name == "cached" else name + "_tokens", 0) or 0
            if isinstance(res.get("total_cost_usd"), (float, int)):
                spent["priced"] += 1
                spent["usd"] += res["total_cost_usd"]
            else:
                spent["unpriced"] += 1
        spent["usd_complete"] = spent["unpriced"] == 0
        spent.update(budgets.view(meta.get("budget"), meta.get("economy", False), chain_children, _autofix_dispatched(settings, chain)))
        info["budget"] = spent
        try:
            info["plan"] = plan.view(root, chain)
        except (plan.PlanError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            info["plan"] = {"error": f"计划不可用：{exc}"}
        try:
            info["patrol"] = patrol.view(root, chain)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            info["patrol"] = {"error": f"巡检记录不可用：{exc}"}
    review_info, review_history = _review_view(info, settings, probe)
    info["acceptance_result"] = info.pop("acceptance", None)
    info["acceptance"] = meta.get("acceptance")
    if meta.get("acceptance_history"):
        info["acceptance_history"] = meta["acceptance_history"]
    return {**info, "timeout_retries": meta.get("timeout_retries", 0), "prompt": meta["prompt"], "argv": meta.get("argv", []), "timeout_s": meta["timeout_s"],
            "created_at": meta["created_at"], "source": meta.get("source", "mcp"),
            "run_dir": meta.get("run_dir", meta["cwd"]), "children": children,
            "review_of": meta.get("review_of"), "review": review_info, "review_history": review_history,
            "continue_of": meta.get("continue_of"),
            "stage": meta.get("stage"), "planner": meta.get("planner"), "planner_id": meta.get("planner_id"),
            "adopts": meta.get("adopts"), "handed_over_to": ownership.handover_target(task_dir),
            "snapshot": {k: v for k, v in (meta.get("snapshot") or {}).items() if k in ("ref", "commit", "branch", "head")} or None,
            "fix_round": meta.get("fix_round") or 0,
            "human_items": chain_human_items(task_id, info, settings, probe),
            "continued_by": [d.name for d in repository.list_task_dirs(root, reverse=False)
                             if _worker_of(d) == meta["worker"]
                             and safe_meta(d).get("continue_of") == task_id] if meta["worker"] in ("kiro", "codex", "claude") else [],
            "can_continue": bool(meta["worker"] in ("codex", "claude") and not meta.get("parent_id") and not meta.get("review_of")
                                 and meta.get("role") != "planner" and (info.get("session_id") or
                                 (info["status"] == "lost" and routing.lead(meta))) and info["status"] != "running")
                            or routing.lead(meta) and meta["worker"] == "kiro" and info["status"] not in ("running", "succeeded")
                            or bool(routing.lead(meta) and meta["worker"] == "kiro" and info["status"] == "succeeded"
                                    and (info.get("kiro_session_id") or meta.get("kiro_session_id")))}


def _autofix_dispatched(settings, root: str | None) -> int:
    """整条任务链已实际派出的自动返工次数；Runner 没启动起来的不算。"""
    if not root:
        return 0
    count = 0
    for d in repository.iter_task_dirs(settings.home / "tasks"):
        m = safe_meta(d)
        if (m.get("source") == "autofix" and routing.lead(m) and (m.get("agent_root") or d.name) == root
                and not str(status(d).get("error") or "").startswith("Runner 启动失败")):
            count += 1
    return count


def _review_info(review_id: str | None, settings, probe=None) -> dict | None:
    if not review_id:
        return None
    try:
        r = get(review_id, task_path(review_id, settings.home / "tasks"), settings.home / "tasks", tail_chars=0, probe=probe)
    except HubError:
        return None
    item = {"task_id": review_id, "status": r["status"], "verdict": r.get("verdict"), "models": r.get("models")}
    if r.get("review_stale"):
        item.update(verdict=None, stale_verdict=r.get("verdict"), review_stale=r["review_stale"])
    return item


def _review_view(info: dict, settings, probe=None) -> tuple[dict | None, list]:
    """当前审查用交付链上的最新一轮；没有链信息时仍用本任务自己的 review_id。更早的轮次放进历史。"""
    if "latest_review_id" in info:
        current = info.get("latest_review_id")
        prior = [rid for rid in info.get("review_ids") or [] if rid != current]
    else:
        current, prior = info.get("review_id"), []
    history = []
    for rid in prior:
        item = _review_info(rid, settings, probe)
        if item:
            history.append(item)
    return _review_info(current, settings, probe), history


def human_items(task_id: str, info: dict, settings, probe=None) -> list[dict]:
    """需要用户决定的事项：Kiro 汇报里的一节 + 它的审查里标为 needs_human 的问题。"""
    from ..decisions import report_human_items
    items = [{"source": "Kiro 汇报" if info["worker"] == "kiro" else "百炼汇报" if info["worker"] == "claude" else "Codex 汇报", "text": t} for t in report_human_items(info.get("output", ""))
             if info.get("role") == "lead"]
    rid = info.get("review_id")
    if info.get("review_of") or info.get("role") == "review":
        rid = task_id
    if rid:
        try:
            reviewed = get(rid, task_path(rid, settings.home / "tasks"), settings.home / "tasks", tail_chars=0, probe=probe)
        except HubError:
            reviewed = {}
        for i in reviewed.get("review_issues", (reviewed.get("verdict") or {}).get("issues", [])):
            if i.get("needs_human"):
                loc = f"{i.get('file', '')}{':' + str(i['line']) if i.get('line') else ''}"
                item = {"source": "独立审查", "text": f"{i.get('problem', '')}" + (f"（{loc}）" if loc else "")}
                if i.get("unit_id") and reviewed.get("review_issues"):
                    item["unit_ids"] = [i["unit_id"]]
                if i.get("evidence") and reviewed.get("review_issues"):
                    item["evidence"] = i["evidence"]
                items.append(item)
    return items


def chain_human_items(task_id: str, info: dict, settings, probe=None) -> list[dict]:
    """沿"任务 → 审查 → 自动修复任务 → 审查 …"收集需要你决定的事项。"""
    items, seen_text, seen_task = [], set(), set()
    cur, cur_info, rnd = task_id, info, 0
    while cur and cur not in seen_task:
        seen_task.add(cur)
        for x in human_items(cur, cur_info, settings, probe):
            key = " ".join(x["text"].split())
            if key not in seen_text:
                seen_text.add(key)
                items.append({**x, "source": x["source"] + (f"（第 {rnd} 轮修复）" if rnd else ""), "task_id": cur})
        if cur_info.get("role") != "lead" or not cur_info.get("review_id"):
            break
        try:
            nxt = get(cur_info["review_id"], task_path(cur_info["review_id"], settings.home / "tasks"), settings.home / "tasks", tail_chars=0, probe=probe).get("autofix_id")
            cur_info = get(nxt, task_path(nxt, settings.home / "tasks"), settings.home / "tasks", tail_chars=0, probe=probe) if nxt else {}
        except HubError:
            break
        cur, rnd = nxt, rnd + 1
    return items


def read_log(task_id: str, stream: str, task_dir: Path, probe=None, offset: int = 0) -> dict:
    """从 offset 字节开始读取日志的新增部分。"""
    from ..workers import strip_ansi
    if stream not in ("stdout", "stderr"):
        raise HubError("stream 只能是 stdout 或 stderr")
    path = task_dir / f"{stream}.log"
    data = b""
    st = status(task_dir, probe)
    size = path.stat().st_size if path.exists() else 0
    offset = max(0, min(offset, size))
    if size > offset:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(LOG_CHUNK)
        for cut in range(4):
            chunk = data[: len(data) - cut] if cut else data
            try:
                chunk.decode("utf-8")
            except UnicodeDecodeError:
                continue
            data = chunk
            break
    esc = data.rfind(b"\x1b")
    if esc != -1 and esc > len(data) - 32 and not re.search(rb"\x1b\[[0-9;?]*[A-Za-z]", data[esc:]):
        data = data[:esc]
    text = strip_ansi(data.decode("utf-8", errors="replace"))
    adapter = _adapter(read_meta(task_dir)["worker"]) if stream == "stdout" else None
    if adapter is not None and adapter.event_stream and text.lstrip().startswith("{"):
        last_nl = data.rfind(b"\n")
        if last_nl >= 0:
            data = data[:last_nl + 1]
        else:
            with path.open("rb") as log:
                log.seek(offset)
                data = log.readline(size - offset)
            if st["status"] == "running" and not data.endswith(b"\n"):
                data = b""
        text = ""
        for line in data.decode("utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
                text += adapter.event_text(e) if isinstance(e, dict) else line + "\n"
            except json.JSONDecodeError:
                text += line + "\n"
    return {
        "data": text, "offset": offset + len(data),
        "size": size, "status": st["status"],
    }


async def wait(task_id: str, wait_s: int, task_dir: Path, root: Path, probe=None) -> dict:
    """等待任务结束。"""
    deadline = time.monotonic() + max(0, min(wait_s, MAX_WAIT_S))
    while time.monotonic() < deadline and status(task_dir, probe)["status"] == "running":
        await asyncio.sleep(1)
    return get(task_id, task_dir, root, probe=probe)


def list_tasks(root: Path, limit: int = 20, worker: str | None = None, st: str | None = None, q: str | None = None, probe=None) -> list[dict]:
    """列出任务。"""
    items = []
    for d in repository.list_task_dirs(root):
        if worker and f"-{worker}-" not in d.name:
            continue
        item = _summary(d, probe)
        if item is None or (st and (item["delivery"] or item["status"]) != st):
            continue
        if q:
            try:
                haystack = " ".join([read_meta(d)["prompt"], item["task_id"], item["session_id"]]).lower()
            except (OSError, ValueError, RecursionError):
                continue
            if q.lower() not in haystack:
                continue
        items.append(item)
        if len(items) >= limit:
            break
    return items


def stats(settings, days: int = 7, probe=None) -> dict:
    """按主任务统计交付。"""
    from ..template_stats import template_stats as _template_stats
    from ..agents import names
    WORKERS = names()

    now = time.time()
    since = now - days * 86400
    per_worker = {w: {"total": 0, "deliveries": 0, "passed": 0, **{s: 0 for s in repository.STATUSES}, "durations": [], "cost_usd": 0.0} for w in WORKERS}
    day_keys = [time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)) for i in reversed(range(days))]
    per_day = {k: {w: 0 for w in WORKERS} for k in day_keys}
    from .. import main_tasks
    rows, records = main_tasks.statistics_snapshot(settings)
    records = list(records)
    for row in rows:
        delivery = row["delivery"]
        if not delivery or delivery in ("running", "validating", "reviewing", "fixing"):
            continue
        if row["lead_created_at"] < since or row["lead_worker"] not in per_worker:
            continue
        w = per_worker[row["lead_worker"]]
        w["deliveries"] += 1
        w["passed"] += int(delivery == "passed")

    for d, meta, item in records:
        created = meta.get("created_at")
        if (not isinstance(created, (int, float)) or created < since or meta.get("worker") not in per_worker
                or item["status"] not in repository.STATUSES):
            continue
        w = per_worker[meta["worker"]]
        w["total"] += 1
        w[item["status"]] += 1
        if item.get("duration_s") is not None:
            w["durations"].append(item["duration_s"])
        cost = item.get("total_cost_usd")
        if cost is None and meta["worker"] == "workbuddy" and item["status"] != "running":
            try:
                cost = get(d.name, d, settings.home / "tasks", tail_chars=0, probe=probe).get("total_cost_usd")
            except HubError:
                pass
        if isinstance(cost, (int, float)):
            w["cost_usd"] += cost
        day = time.strftime("%Y-%m-%d", time.localtime(created))
        if day in per_day:
            per_day[day][meta["worker"]] += 1
    result = {}
    for name, w in per_worker.items():
        durations = w.pop("durations")
        finished = w["total"] - w["running"]
        result[name] = {
            **w,
            "delivery_rate": round(w["passed"] / w["deliveries"], 3) if w["deliveries"] else None,
            "success_rate": round(w["succeeded"] / finished, 3) if finished else None,
            "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else None,
            "cost_usd": round(w["cost_usd"], 4),
        }
    template_data = _template_stats(settings, days, snapshot=(rows, records))
    return {
        "days": days,
        "workers": result,
        "per_day": [{"date": k, **v} for k, v in per_day.items()],
        "templates": template_data["templates"],
        "saver": template_data["saver"],
    }


def parse_dsh_lines(text: str) -> list[dict]:
    """解析 dsh JSON 事件流。"""
    from ..workers import _dsh_events
    return _dsh_events(text)
