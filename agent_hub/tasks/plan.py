"""主控任务链的持久化计划。

每条主控链（agent_root）在 Hub 私有任务目录 <home>/tasks/<agent_root>/plan/ 里维护：
  plan.json   结构化计划：目标、补充需求、子任务、依赖、负责人、进度、验收、交接
  PLAN.md     同一份计划的可读版本
  .lock       跨进程互斥，读-合并-写在锁内完成，并发更新不会互相覆盖

计划只由 Hub 写入。进度、子任务、验收和交接每次都从真实任务记录重新生成；补充需求既记在计划里，
也记在对应续跑任务的 meta.json 里，计划文件损坏时可以从任务记录完整重建。文件不写进项目目录，
不会出现在 git diff 或独立审查里。
"""
from __future__ import annotations

import json
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

from ..infrastructure.locking import exclusive_lock
from ..infrastructure.storage import atomic_write
from ..tasks import ownership
from ..tasks import query
from ..tasks import repository

VERSION = 1
PLAN_DIR = "plan"
# 网页“继续”没有填写内容时使用的默认文字，不算补充需求（兼容没有 requirement 字段的旧记录）
DEFAULT_CONTINUE = ("继续完成上一轮未完成的工作。", "继续上一轮任务")
REPORT_TAIL = 1500


class PlanError(Exception):
    pass


def chain_of(meta: dict, task_id: str, metas: dict[str, dict] | None = None) -> str | None:
    """任务所属的主控链；不属于任何主控链时返回 None。"""
    from .. import routing
    if not meta:
        return None
    if meta.get("review_of"):
        root = meta.get("review_root")
        if root:
            return root
        target = (metas or {}).get(meta["review_of"])
        return (target.get("agent_root") or meta["review_of"]) if target is not None else None
    if meta.get("parent_id"):
        if meta.get("budget_root"):
            return meta["budget_root"]
        parent = (metas or {}).get(meta["parent_id"])
        return (parent.get("agent_root") or meta["parent_id"]) if parent is not None else meta["parent_id"]
    if routing.lead(meta):
        return meta.get("agent_root") or task_id
    return None


def plan_dir(root: Path, chain: str | None) -> Path | None:
    from ..tasks.repository import TASK_ID_RE
    if not chain or not TASK_ID_RE.match(chain) or not (root / chain / "meta.json").is_file():
        return None
    return root / chain / PLAN_DIR


@contextmanager
def _locked(folder: Path):
    if not folder.is_dir():
        # 不改变任务目录的 mtime：没有 runner.pid 的任务靠 mtime 判断是否丢失
        parent = folder.parent.stat()
        folder.mkdir(exist_ok=True)
        os.utime(folder.parent, ns=(parent.st_atime_ns, parent.st_mtime_ns))
    with exclusive_lock(folder / ".lock"):
        yield


def _atomic_write(path: Path, text: str) -> None:
    """使用公共 atomic_write（sync=True）。"""
    atomic_write(path, text, sync=True)


def _valid(data, chain: str) -> bool:
    if not isinstance(data, dict) or data.get("version") != VERSION or data.get("chain") != chain:
        return False
    number = (int, float)
    if (not isinstance(data.get("revision"), int) or isinstance(data["revision"], bool) or data["revision"] < 1
            or not isinstance(data.get("requirements"), list)
            or not isinstance(data.get("created_at"), number) or isinstance(data["created_at"], bool)):
        return False
    if not all(isinstance(r, dict) and isinstance(r.get("text"), str) and r["text"].strip()
               and isinstance(r.get("task_id") or "", str)
               and isinstance(r.get("at") or 0, number) for r in data["requirements"]):
        return False
    recovered = data.get("recovered", [])
    return isinstance(recovered, list) and all(
        isinstance(x, dict) and isinstance(x.get("at") or 0, number) and isinstance(x.get("backup") or "", str)
        for x in recovered)


def _load(folder: Path, chain: str) -> tuple[dict | None, dict | None]:
    """返回 (已保存的计划, 损坏时的恢复记录)。损坏的文件改名备份，不删除。"""
    path = folder / "plan.json"
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        data = None
    if _valid(data, chain):
        return data, None
    return None, {"at": time.time(), "backup": _backup(path, "plan.json") or None, "file": "plan.json"}


def _markdown(folder: Path) -> str | None:
    try:
        return (folder / "PLAN.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _backup(path: Path, name: str):
    """把损坏的文件改名保留；文件不存在时返回 False，改名失败返回 None。"""
    if not path.exists():
        return False
    target = path.with_name(f"{name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}")
    try:
        path.replace(target)
        return target.name
    except OSError:
        return None


def _short(text: str, limit: int = 80) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line[:limit]


def _round_requirement(meta: dict) -> str | None:
    if "requirement" in meta:  # 新记录：派发时明确记录
        return (meta.get("requirement") or "").strip() or None
    # 旧记录：网页续接的 prompt 就是补充要求；自动修复（autofix）的内容是审查问题，不算需求
    if meta.get("continue_of") and meta.get("source") == "web":
        text = (meta.get("prompt") or "").strip()
        return text if text and text not in DEFAULT_CONTINUE else None
    return None


def _report(task_dir: Path, meta: dict) -> str:
    from ..workers import parse_output
    try:
        stdout = (task_dir / "stdout.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return parse_output(meta.get("worker", ""), stdout)["text"]


def build(root: Path, chain: str) -> dict:
    """从任务记录生成计划内容（不含修订号和补充需求的合并）。"""
    from .. import lifecycle, progress
    from ..decisions import report_human_items
    metas: dict[str, dict] = {}
    for d in root.iterdir():
        if d.is_dir() and repository.TASK_ID_RE.match(d.name):
            m = ownership.safe_meta(d)
            if m:
                metas[d.name] = m
    if chain not in metas:
        raise PlanError(f"任务链根记录不存在: {chain}")
    by_time = sorted(metas.items(), key=lambda kv: (kv[1].get("created_at") or 0, kv[0]))
    rounds, subtasks, reviews, requirements = [], [], [], []
    statuses: dict[str, dict] = {}

    def status_of(name):
        if name not in statuses:
            statuses[name] = query.status(root / name)
        return statuses[name]

    for name, meta in by_time:
        if chain_of(meta, name, metas) != chain:
            continue
        res = status_of(name)
        if meta.get("review_of"):
            reviews.append({"task_id": name, "worker": meta.get("worker"), "review_of": meta["review_of"],
                            "status": res["status"], "verdict": res.get("verdict_value")})
        elif meta.get("parent_id"):
            subtasks.append({
                "task_id": name, "worker": meta.get("worker"), "model": meta.get("model") or "",
                "title": _short(meta.get("prompt", "")), "status": res["status"],
                "optional": bool(meta.get("optional")), "retry_of": meta.get("retry_of"),
                "depends_on": (meta.get("depends_on") or []) + ([meta["retry_of"]] if meta.get("retry_of") else []),
                "source_lead": meta["parent_id"], "owner": ownership.child_owner(meta, root),
                "isolated": bool(meta.get("isolated_child")),
                "branch": f"agent/{name}" if meta.get("isolated_child") else None,
                "cwd": meta.get("cwd"), "created_at": meta.get("created_at"),
                "duration_s": res.get("duration_s"), "error": (res.get("error") or "")[:300] or None,
            })
        else:
            requirement = _round_requirement(meta) if name != chain else None
            if requirement:
                requirements.append({"text": requirement, "task_id": name, "at": meta.get("created_at") or 0})
            rounds.append({
                "task_id": name, "worker": meta.get("worker"), "status": res["status"],
                "delivery": lifecycle.delivery(root / name, res, query.status),
                "source": meta.get("source"), "continue_of": meta.get("continue_of"),
                "adopts": meta.get("adopts"), "handed_over_to": ownership.handover_target(root / name),
                "fix_round": meta.get("fix_round") or 0, "created_at": meta.get("created_at"),
                "finished_at": res.get("finished_at"), "resumable": bool(res.get("resumable")),
                "session_id": res.get("kiro_session_id") or res.get("session_id")
                              or meta.get("kiro_session_id") or meta.get("session_id"),
                "error": (res.get("error") or "")[:300] or None,
                "validation": res.get("validation"),
            })

    # 必需子任务：成功，或被成功的重试取代（与 runner 收尾时的判断一致）
    by_id = {s["task_id"]: s for s in subtasks}
    resolved = {s["task_id"] for s in subtasks if s["status"] == "succeeded"}
    for name in list(resolved):
        while (name := by_id[name]["retry_of"]) in by_id and name not in resolved:
            resolved.add(name)
    for s in subtasks:
        s["resolved"] = s["task_id"] in resolved
        s["superseded_by"] = sorted(o["task_id"] for o in subtasks if o["retry_of"] == s["task_id"]) or None
    # 计划保留每次执行，进度和阻塞项按任务中心的逻辑子任务口径计算。
    units = progress.summarize(rounds + subtasks, metas, statuses)["units"]
    required = [unit for unit in units if not unit["optional"]]
    running = [unit["task_id"] for unit in units if unit["status"] == "running"]
    blocking = [unit["task_id"] for unit in required if not unit["done"] and unit["status"] != "running"]
    counts: dict[str, int] = {}
    for s in subtasks:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    done = sum(unit["done"] for unit in required)

    root_meta = metas[chain]
    latest = rounds[-1] if rounds else None
    active = next((r for r in reversed(rounds) if r["status"] == "running"), None)
    current = active or latest
    finished = next((r for r in reversed(rounds) if r["status"] != "running"), None)
    report = _report(root / finished["task_id"], metas[finished["task_id"]]) if finished else ""
    human = report_human_items(report) if finished and finished["status"] == "succeeded" else []
    review = reviews[-1] if reviews else None
    latest_meta = metas[latest["task_id"]] if latest else root_meta
    stage = None
    if root_meta.get("planner_id") and repository.TASK_ID_RE.match(root_meta["planner_id"]):
        pid = root_meta["planner_id"]
        pres = status_of(pid)
        drafted = pres.get("execution_plan") or {}
        stage = {"planner_id": pid, "worker": (metas.get(pid) or {}).get("worker") or root_meta.get("planner"),
                 "status": pres["status"], "summary": drafted.get("summary", ""), "steps": drafted.get("steps", []),
                 "acceptance": drafted.get("acceptance", []), "risks": drafted.get("risks", [])}

    if current and current["status"] == "running":
        next_step = f"主控 {current['task_id']} 正在执行"
    elif current and current["resumable"]:
        next_step = "主控因网络中断退出，子任务保留；继续该任务即可接管"
    elif blocking:
        next_step = "必需子任务未成功：" + ", ".join(blocking) + "，请检查执行结果和合入情况"
    elif human:
        next_step = "等待用户决定，决定后继续任务并写入补充要求"
    elif current and current["delivery"] == "passed":
        next_step = "已交付"
    elif current:
        next_step = f"最近一轮状态：{current['status']} / 交付：{current['delivery']}"
    else:
        next_step = ""

    return {
        "version": VERSION, "chain": chain,
        "project": root_meta.get("project") or root_meta.get("cwd"),
        "goal": root_meta.get("prompt", ""),
        "derived_requirements": requirements, "stage": stage,
        "rounds": rounds, "subtasks": subtasks, "reviews": reviews,
        "progress": {
            "total": len(subtasks), "by_status": counts, "required": len(required), "required_done": done,
            "percent": round(done * 100 / len(required)) if required else None,
            "running": running, "blocking": blocking,
            "current_round": current["task_id"] if current else None,
            "round_status": current["status"] if current else None,
            "delivery": current["delivery"] if current else None,
        },
        "acceptance": {
            "tests": latest_meta.get("tests") or [],
            "validation": latest["validation"] if latest else None,
            "review": review, "delivery": current["delivery"] if current else None,
            "required_subtasks": f"{done}/{len(required)}",
        },
        "handover": {
            "current_lead": current["task_id"] if current else None,
            "status": current["status"] if current else None,
            "session_id": current["session_id"] if current else None,
            "resumable": bool(current and current["resumable"]),
            "handovers": [{"from": r["adopts"], "to": r["task_id"]} for r in rounds if r["adopts"]],
            "pending": running + blocking, "human_items": human, "next_step": next_step,
            "last_report": report[-REPORT_TAIL:] if report else "",
        },
    }


def _merge_requirements(*groups) -> list[dict]:
    seen, out = set(), []
    for group in groups:
        for r in group or []:
            text = (r.get("text") or "").strip()
            key = r.get("task_id") or text
            if text and key not in seen:
                seen.add(key)
                out.append({"text": text, "task_id": r.get("task_id") or None, "at": r.get("at") or 0})
    out.sort(key=lambda r: (r["at"], r["task_id"] or ""))
    return out


VOLATILE = ("revision", "created_at", "updated_at")


def update(root: Path, chain: str, requirement: dict | None = None) -> dict:
    """在锁内重新生成并保存计划；内容没变化时不改写文件。返回最新计划。"""
    folder = plan_dir(root, chain)
    if folder is None:
        raise PlanError(f"任务链不存在: {chain}")
    with _locked(folder):
        stored, recovered = _load(folder, chain)
        fresh = build(root, chain)
        project = fresh.get("project")
        if project and folder.resolve().is_relative_to(Path(project).resolve()):
            raise PlanError("Hub 目录位于项目内，不写入计划，避免进入项目 diff")
        derived = fresh.pop("derived_requirements")
        fresh["requirements"] = _merge_requirements((stored or {}).get("requirements"), derived,
                                                    [requirement] if requirement else [])
        history = list((stored or {}).get("recovered") or [])
        if recovered:
            history.append(recovered)
        if history:
            fresh["recovered"] = history[-5:]
        now = time.time()
        old = {k: v for k, v in (stored or {}).items() if k not in VOLATILE}
        if stored is not None and old == fresh:
            if _markdown(folder) == render(stored):
                return stored
            # plan.json 有效但 PLAN.md 缺失、损坏或停在上一次写入之前：备份后按计划重写，并记录恢复
            backup = _backup(folder / "PLAN.md", "PLAN.md")
            if backup is not False:
                fresh["recovered"] = (history + [{"at": now, "backup": backup, "file": "PLAN.md"}])[-5:]
        fresh.update(revision=(stored or {}).get("revision", 0) + 1,
                     created_at=(stored or {}).get("created_at") or now, updated_at=now)
        _atomic_write(folder / "plan.json", json.dumps(fresh, ensure_ascii=False, indent=2))
        _atomic_write(folder / "PLAN.md", render(fresh))
        return fresh


def refresh_task(root: Path, task_id: str, meta: dict | None = None) -> dict | None:
    """任务记录变化后刷新它所属的计划；不属于主控链或链根已不存在时什么都不做。"""
    meta = meta if meta is not None else ownership.safe_meta(root / task_id)
    metas = None
    if meta.get("parent_id") and not meta.get("budget_root") or meta.get("review_of") and not meta.get("review_root"):
        metas = {n: ownership.safe_meta(root / n) for n in (meta.get("parent_id"), meta.get("review_of")) if n}
    chain = chain_of(meta, task_id, metas)
    if plan_dir(root, chain) is None:
        return None
    return update(root, chain)


def _peek(folder: Path, chain: str) -> tuple[dict | None, bool]:
    """只读取已保存的计划：返回 (有效计划, plan.json 是否损坏)。不备份、不改名、不建目录。"""
    path = folder / "plan.json"
    if not path.exists():
        return None, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        data = None
    return (data, False) if _valid(data, chain) else (None, True)


def view(root: Path, chain: str, _retry: bool = True) -> dict:
    """详情 API 用的只读视图：最新计划 + PLAN.md 文本，不创建、改写、改名或修复任何文件。

    已保存的计划与任务记录一致时原样返回。否则按任务记录在内存中生成，修订号沿用已保存的版本，
    并标出 pending_refresh 和 damaged。落盘与修复只经 update / refresh_task 等显式写操作完成。
    """
    folder = plan_dir(root, chain)
    if folder is None:
        raise PlanError(f"任务链不存在: {chain}")
    for attempt in range(2):  # 读取两个文件之间若有其他进程写入新修订，重读一次
        stored, broken = _peek(folder, chain)
        md = _markdown(folder)
        if stored is None or md == render(stored) or attempt:
            break
    fresh = build(root, chain)
    project = fresh.get("project")
    if project and folder.resolve().is_relative_to(Path(project).resolve()):
        raise PlanError("Hub 目录位于项目内，不写入计划，避免进入项目 diff")
    derived = fresh.pop("derived_requirements")
    fresh["requirements"] = _merge_requirements((stored or {}).get("requirements"), derived, [])
    history = list((stored or {}).get("recovered") or [])
    if history:
        fresh["recovered"] = history[-5:]
    old = {k: v for k, v in (stored or {}).items() if k not in VOLATILE}
    if stored is not None and old == fresh and md == render(stored):
        return {**stored, "markdown": md}
    if _retry and _peek(folder, chain) != (stored, broken):
        return view(root, chain, _retry=False)  # 生成期间有其他进程写入新修订，按新版本重新判断
    damaged = ["plan.json"] if broken else []
    if ((stored is not None and md is not None and md != render(stored))
            or (md is None and (folder / "PLAN.md").exists())):
        damaged.append("PLAN.md")
    data = {**fresh, "revision": (stored or {}).get("revision", 0),
            "created_at": (stored or {}).get("created_at"), "updated_at": (stored or {}).get("updated_at"),
            "pending_refresh": True}
    if damaged:
        data["damaged"] = damaged
    return {**data, "markdown": render(data)}


def _cell(value) -> str:
    return str(value if value not in (None, "") else "-").replace("|", "\\|").replace("\n", " ")


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"


def _block(text: str) -> str:
    return "\n".join("> " + ln if ln else ">" for ln in (text or "").strip().splitlines()) or "> （空）"


def render(plan: dict) -> str:
    p, a, h = plan["progress"], plan["acceptance"], plan["handover"]
    lines = [f"# 执行计划 · {plan['chain']}", "",
             f"- 项目：{plan.get('project') or '-'}",
             f"- 修订：r{plan.get('revision', 0)} · 更新于 {_when(plan.get('updated_at'))}",
             f"- 当前主控：{h['current_lead'] or '-'}（{h['status'] or '-'}） · 交付：{p['delivery'] or '-'}"]
    if plan.get("damaged"):
        lines.append(f"- 注意：计划文件 {'、'.join(plan['damaged'])} 损坏或未同步，尚未修复。"
                     "以下内容按任务记录生成，刷新计划后备份原文件并重写")
    elif plan.get("pending_refresh"):
        lines.append("- 注意：计划有尚未保存的更新，以下内容按任务记录实时生成")
    for item in plan.get("recovered") or []:
        lines.append(f"- 注意：{_when(item.get('at'))} 计划文件 {item.get('file') or 'plan.json'} 损坏，已从任务记录重建"
                     + (f"，原文件备份为 {item['backup']}" if item.get("backup") else ""))
    lines += ["", "## 目标", "", _block(plan.get("goal", "")), "", "## 补充需求", ""]
    reqs = plan.get("requirements") or []
    for i, r in enumerate(reqs, 1):
        body = r["text"].strip().splitlines()
        lines.append(f"{i}. {body[0]}" + (f"（来自 {r['task_id']}）" if r.get("task_id") else ""))
        lines += ["   " + ln for ln in body[1:]]
    if not reqs:
        lines.append("无")
    stage = plan.get("stage")
    if stage:
        lines += ["", "## 规划阶段", "",
                  f"- 规划者：{stage['worker'] or '-'} · 任务 {stage['planner_id']}（{stage['status']}，只读）"]
        if stage.get("summary"):
            lines.append(f"- 方案：{stage['summary']}")
        for s in stage.get("steps") or []:
            deps = f"，依赖 {', '.join(s['depends_on'])}" if s.get("depends_on") else ""
            lines.append(f"- [{s['id']}] {s['title']}（建议 {s.get('owner') or 'auto'}{deps}）验收：{s['acceptance']}")
        lines += [f"- 整体验收：{x}" for x in stage.get("acceptance") or []]
        lines += [f"- 风险：{x}" for x in stage.get("risks") or []]
    percent = f"（{p['percent']}%）" if p["percent"] is not None else ""
    lines += ["", "## 进度", "",
              f"- 必需子任务完成 {p['required_done']}/{p['required']}{percent}，共 {p['total']} 次子任务执行",
              "- 状态分布：" + (", ".join(f"{k} {v}" for k, v in sorted(p["by_status"].items())) or "无"),
              f"- 运行中：{', '.join(p['running']) or '无'}",
              f"- 阻断交付：{', '.join(p['blocking']) or '无'}",
              "", "## 子任务", ""]
    if plan["subtasks"]:
        lines += ["| 任务 | 执行者 | 状态 | 必需 | 依赖 | 来源主控 | 负责人 | 内容 |", "|---|---|---|---|---|---|---|---|"]
        for s in plan["subtasks"]:
            state = s["status"] + ("（已由重试解决）" if s["resolved"] and s["status"] != "succeeded" else "")
            lines.append("| " + " | ".join(_cell(x) for x in (
                s["task_id"], s["worker"] + (f" / {s['model']}" if s["model"] else ""), state,
                "可选" if s["optional"] else "必需", ", ".join(s["depends_on"]), s["source_lead"], s["owner"],
                s["title"] + (f"（分支 {s['branch']}）" if s["branch"] else ""))) + " |")
    else:
        lines.append("暂无")
    tests = a["tests"]
    review = a["review"]
    lines += ["", "## 验收", "",
              "- 项目测试：" + ("；".join(" ".join(c) for c in tests) if tests else "未配置"),
              f"- 测试结果：{a['validation'] or '-'}",
              f"- 必需子任务：{a['required_subtasks']}",
              "- 独立审查：" + (f"{review['task_id']}（{review['status']}，结论 {review['verdict'] or '-'}）" if review else "无"),
              f"- 交付状态：{a['delivery'] or '-'}",
              "", "## 交接", "",
              f"- 下一步：{h['next_step'] or '-'}",
              f"- 会话：{h['session_id'] or '-'}" + ("（可续跑）" if h["resumable"] else ""),
              "- 移交记录：" + ("；".join(f"{x['from']} → {x['to']}" for x in h["handovers"]) or "无"),
              f"- 待处理子任务：{', '.join(h['pending']) or '无'}",
              "- 需要用户决定：" + ("；".join(h["human_items"]) or "无"),
              "", "### 轮次", ""]
    for r in plan["rounds"]:
        extra = [x for x in (f"续跑自 {r['continue_of']}" if r["continue_of"] else "",
                             f"接管 {r['adopts']} 的子任务" if r["adopts"] else "",
                             f"子任务已移交 {r['handed_over_to']}" if r["handed_over_to"] else "",
                             f"自动修复第 {r['fix_round']} 轮" if r["fix_round"] else "",
                             "网络中断可续跑" if r["resumable"] else "",
                             f"错误：{r['error']}" if r["error"] else "") if x]
        lines.append(f"- {r['task_id']} · {r['worker']} · {r['status']} / {r['delivery']} · {_when(r['created_at'])}"
                     + (f"（{'；'.join(extra)}）" if extra else ""))
    if h["last_report"]:
        lines += ["", "### 最近一轮汇报", "", "```text", h["last_report"].replace("```", "ʼʼʼ"), "```"]
    return "\n".join(lines) + "\n"
