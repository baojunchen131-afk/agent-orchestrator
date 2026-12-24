"""Codex 主控断线恢复。只采信当前进程的 JSONL 事件，不匹配工具输出或历史日志。"""
import json
from ..tasks import query
import re
from pathlib import Path

_SESSION = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
_NETWORK = re.compile(
    r"request timed out|request_timeout|connection (?:reset|refused|closed|timed out)|"
    r"stream disconnected before completion|error sending request|network is unreachable|"
    r"temporary failure in name resolution|unexpected status (?:502|503|504)\b", re.I)
_DENIED = re.compile(r"\b(?:400|401|403|429)\b|quota|rate.limit|unauthorized|authentication|invalid.api.key|"
                     r"permission denied|usage limit|billing|context.window", re.I)
_RECONNECT = re.compile(r"^Reconnecting\.{3}\s*(\d+)/(\d+)", re.I)
WINDOW_S = 240


class Stream:
    def __init__(self, path: Path, offset=0, expected=None):
        self.path, self.offset, self.expected = path, offset, expected
        self.session = self.reason = None
        self.active = set()
        self.reconnects = 0
        self.invalid = False
        self.wrong_session = False

    def update(self, final=False):
        with self.path.open("rb") as log:
            log.seek(self.offset)
            for line in log:
                if not final and not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    self.reason = None
                    self.reconnects = 0
                    continue
                if isinstance(event, dict):
                    self.feed(event)

    def feed(self, event):
        kind = event.get("type")
        self.reason = None
        if kind == "thread.started":
            sid = event.get("thread_id")
            if (not isinstance(sid, str) or not _SESSION.fullmatch(sid)
                    or (self.expected and sid != self.expected) or (self.session and sid != self.session)):
                self.invalid = self.wrong_session = True
            else:
                self.session = sid
        if kind in ("item.started", "item.completed"):
            item = event.get("item")
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                if kind == "item.started":
                    self.active.add(item["id"])
                else:
                    self.active.discard(item["id"])
        if kind not in ("error", "turn.failed"):
            self.reconnects = 0
            return
        detail = event.get("error") or event
        message = str(detail.get("message", "") if isinstance(detail, dict) else detail)
        if _DENIED.search(message):
            self.invalid = True
        network = _NETWORK.search(message)
        if not network or self.invalid or not self.session or self.active:
            self.reconnects = 0
            return
        self.reason = network.group()
        self.reconnects = self.reconnects + 1 if _RECONNECT.match(message) else 0

    def stalled(self, remaining):
        if remaining > WINDOW_S:
            return False
        self.update()
        return self.reconnects >= 2 and bool(self.reason)


def resume_argv(argv, session):
    # 手动续跑也可能断线，不能重复追加 resume。
    prefix = argv[:-3] if argv[-3:-2] == ["resume"] else argv[:-1]
    return [*prefix, "resume", session, "-"]


def prompt(directory, meta):
    from .. import intervention
    from ..tasks.ownership import owned_children
    children = []
    for tid, child in owned_children(directory.name, directory.parent).items():
        children.append({"task_id": tid, "unit_id": child.get("unit_id"), "worker": child.get("worker"),
                         "status": query.status(directory.parent / tid)["status"],
                         "prompt": child.get("prompt", "")[:160]})
    main = meta.get("main_id") or directory.name
    store = intervention._load(directory.parent.parent / "decisions" / (main + ".json"))
    answers = intervention.choices([i for i in store["items"].values()
                                    if i.get("received_by") == directory.name and i["state"] == "dispatched"])
    return ("网络中断，已续接原 Codex 会话。继续原任务，不要从头开始或重复派发。"
            "先用 get_task 核对已有结果，用 wait_task 等待运行中任务。已确认的答复不要重复询问，"
            "ask 或 reject 不授权操作。未确认的决策用 decision_exchange 查询并确认。"
            "检查已有文件和验收结果，完成剩余工作后按原格式汇报。\n"
            + json.dumps({"children": children, "confirmed": answers}, ensure_ascii=False))
