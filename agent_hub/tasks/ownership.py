"""任务归属、会话互斥、交接关系。"""
from __future__ import annotations

from pathlib import Path

from ..errors import HubError
from . import repository

HANDOVER = "handover"  # 可续跑的中断主控目录里记录接管它子任务的续跑主控 ID


# 辅助函数：安全读取元数据（失败返回空字典）
def safe_meta(task_dir: Path) -> dict:
    return repository.read_meta(task_dir, strict=False)


def handover_target(lead_dir: Path) -> str | None:
    """lead_dir 的子任务已移交给哪个主控；只认对方 meta 里 adopts 指回来的记录。"""
    try:
        target = (lead_dir / HANDOVER).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not repository.TASK_ID_RE.match(target) or safe_meta(lead_dir.parent / target).get("adopts") != lead_dir.name:
        return None
    return target


def child_owner(meta: dict, root: Path) -> str | None:
    """子任务当前的有效主控：从来源 parent_id 出发，沿续跑移交记录走到最新一轮。"""
    owner = meta.get("parent_id")
    seen = set()
    while owner and owner not in seen and repository.TASK_ID_RE.match(owner):
        seen.add(owner)
        target = handover_target(root / owner)
        if target:
            owner = target
        else:
            break
    return owner


def owned_children(lead_id: str, root: Path) -> dict[str, dict]:
    """lead_id 当前负责的子任务（自己派发的和接管的）：{task_id: meta}。"""
    found = {}
    for child in repository.iter_task_dirs(root):
        if child.name != lead_id:
            meta = safe_meta(child)
            if meta.get("parent_id") and child_owner(meta, root) == lead_id:
                found[child.name] = meta
    return found


def check_owner(task_id: str, owner: str, task_dir: Path, root: Path) -> dict:
    """检查任务归属，返回元数据。非本主控子任务抛 HubError。"""
    meta = safe_meta(task_dir)
    # 正式独立审查没有 parent_id，按 review_of / review_root 归属被审查的主任务（外部主控用 request_review 发起后要能查询结论）
    if child_owner(meta, root) != owner and owner not in (meta.get("review_of"), meta.get("review_root")):
        raise HubError("主控只可查询自己的子任务")
    return meta


def session_key(meta: dict) -> tuple[str, str] | None:
    """提取会话标识键。"""
    sid = meta.get("kiro_session_id") or meta.get("session_id")
    return (meta.get("worker", ""), sid) if sid else None


def check_session_free(worker: str, continue_info: dict, root: Path, status_func) -> None:
    """续跑互斥（在派发锁内调用）：同一 worker 的同一会话或同一任务链同时只能有一个运行中的任务。"""
    sid = continue_info.get("session_id")
    root_id = continue_info.get("agent_root")
    prior = continue_info.get("task_id")
    for d in repository.iter_task_dirs(root):
        m = safe_meta(d)
        if not m or m.get("worker") != worker or status_func(d)["status"] != "running":
            continue
        same_chain = bool(root_id) and (m.get("agent_root") or d.name) == root_id
        if d.name == prior or same_chain or (sid and session_key(m) == (worker, sid)):
            raise HubError(f"同一会话的任务 {d.name} 正在运行，请等它结束")
