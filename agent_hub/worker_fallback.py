"""主控等待自动派发的子任务时，处理执行程序无法启动的权限故障。"""
import os

from . import hub
from .tasks import query


def replacement(task_id, result, settings):
    """只替换尚未执行的自动 Worker。模型文本和工具审批失败都不能触发换人。"""
    owner = os.environ.get(hub.PARENT_ENV)
    if not owner or result.get("status") != "failed" or not result.get("launch_permission_denied"):
        return None
    meta = hub.check_owner(task_id, owner, settings)
    parent = hub.task_path(owner, settings)
    lead = query.read_meta(parent)
    if (meta.get("requested") not in ("auto", "random") or meta.get("retry_of")
            or lead.get("preferred_worker", "auto") not in ("auto", "random") or lead.get("saver")
            or lead.get("recovery") is not None or result.get("retry_pause")
            or query.status(parent)["status"] != "running"):
        return None
    for tid, other in hub.owned_children(owner, parent.parent).items():
        if other.get("retry_of") == task_id:
            return tid
    isolated = meta.get("isolated_child", False)
    cwd = lead["cwd"] if isolated else meta["cwd"]
    task = hub.delegate("auto", meta["prompt"], cwd, meta["timeout_s"], settings,
                        source="mcp", isolate=isolated, retry_of=task_id)
    return task["task_id"]
