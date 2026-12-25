"""三层状态的取值与合法性（Plan2 D1）。取值与迁移前一致，见 docs/plan2-states.md。

- 执行状态：单次执行（一个任务目录）的结果，写在 result.json；lost 由查询时推断，不写入。
- 子任务单元进度：按 unit_id 归并同一逻辑子任务的多次执行，只读计算（progress.summarize）。
- 主任务交付结论：主控链的交付（lifecycle.delivery）与任务中心状态（main_tasks）。
"""
from __future__ import annotations

from .repository import STATUSES

EXECUTION_STATES = STATUSES  # running, succeeded, failed, timeout, cancelled, lost
WRITABLE_STATES = ("succeeded", "failed", "timeout", "cancelled")  # Runner 与派发写入 result.json 的取值
INFERRED_STATES = ("running", "lost")  # 只由 PID、启动宽限期和结果文件推断
UNIT_STATES = ("done", "running", "blocked")  # 必需单元：成功且已整合为 done；失败、取消、未整合或待人工为 blocked
DELIVERY_STATES = ("running", "validating", "reviewing", "fixing", "needs_human", "unverified", "reviewed",
                   "rejected", "passed", "failed", "timeout", "cancelled", "lost")
MAIN_STATES = ("running", "attention", "validating", "reviewing", "completed", "abnormal", "unverified", "succeeded")


class StateError(ValueError):
    pass


def check_result(result: dict) -> None:
    """写入 result.json 前的合法性检查：只能写终态，running 与 lost 不能落盘。"""
    status = result.get("status") if isinstance(result, dict) else None
    if status not in WRITABLE_STATES:
        raise StateError(f"result.json 的状态只能是 {', '.join(WRITABLE_STATES)}，收到 {status!r}")
