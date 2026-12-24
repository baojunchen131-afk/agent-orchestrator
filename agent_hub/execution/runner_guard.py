"""记录单个 Runner 启动过的全部独立进程组。仅在 Runner 已失联时检查接管条件。"""
import json
import os
from pathlib import Path
import subprocess

from ..config import _atomic_write
from ..errors import HubError

FILE = "runner-groups.json"


class RunnerGroups:
    def __init__(self, directory: Path):
        self.path = directory / FILE
        self.groups = []

    def _record(self, launching: bool):
        _atomic_write(self.path, json.dumps({"launching": launching, "groups": self.groups}))

    def start(self, argv, **kwargs) -> subprocess.Popen:
        # 在创建进程前封住空窗。若此时 Runner 崩溃，无法确认是否已创建新进程。
        self._record(True)
        proc = subprocess.Popen(argv, start_new_session=True, **kwargs)
        self.groups.append(proc.pid)
        try:
            self._record(False)
        except OSError:
            # 仍保留 launching 标记。已启动的进程必须交回 Runner 监管，不能当作启动失败。
            pass
        return proc


def ensure_released(directory: Path) -> None:
    """由派发锁内已确认原 Runner 退出的调用方调用。信号 0 只查询，不终止进程。"""
    try:
        record = json.loads((directory / FILE).read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError) as exc:
        raise HubError("无法读取 Runner 进程组记录，不能接管") from exc
    if not isinstance(record, dict) or record.get("launching") is not False:
        raise HubError("Runner 进程启动状态不明，不能接管")
    groups = record.get("groups")
    if not isinstance(groups, list) or not groups or any(type(g) is not int or g <= 1 for g in groups):
        raise HubError("Runner 进程组记录无效，不能接管")
    for pgid in groups:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            continue
        except (OSError, OverflowError) as exc:
            raise HubError("无法确认原进程组已退出，不能接管") from exc
        raise HubError(f"原进程组 {pgid} 仍在运行，不能接管")
