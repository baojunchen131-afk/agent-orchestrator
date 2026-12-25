"""结构化问题上报。只认 ```hub_issue 代码块，不解析普通日志或 ```json。

执行者无论填写什么，action 都是 report。主控用同一格式分类为
notify、self、user、approval，并且必须给出 reason。
L0/L1 不升级；L3 的 approval 只表示待审批，不得自动批准；
证据或理由不明确时，不默认 approval。
"""
from __future__ import annotations

import json
import re

WORKER_HINT = (
    "需要上报时，在输出末尾追加一个 ```hub_issue JSON 代码块，普通日志不要用这个标记。"
    "字段：question、evidence、tried、impact、recommendation、options、blocking、level（L0到L3）、unit_ids。"
    "不要填写 action，也不要声称已经批准。"
)
SCHEDULE_HINT = (
    "多个有依赖的子任务可用 schedule_tasks(tasks=[{id,prompt,worker,depends_on,priority,isolate}]) 批量调度，"
    "返回 done=false 时必须继续空参调用 schedule_tasks() 直到 done=true，不要用 delegate_task 重复派发这些节点。"
)
LEAD_HINT = (
    "如有问题，填写 question、evidence、tried、impact、recommendation、options、blocking、level、unit_ids。"
    "从 wait_task/get_task 的 hub_issues 核对执行者上报，保留问题原文和 unit_ids。"
    "运行中需要用户答复时，调用 decision_exchange(questions=[...]) 上报一组 L2/user 或 L3/approval 问题。"
    "可先处理独立工作，收尾前用 decision_exchange() 查询。ready 时用 ack_batch 确认后按答复执行，"
    "若返回 recovery 清单，只能按清单用 retry_of 恢复，保持隔离并遵守依赖顺序。"
    "ask 仅追问、reject 表示拒绝，不得执行原操作。pending 时可结束，Hub 会保留问题。确认后可提交下一批新问题。已确认的问题不要再上报。"
    "核对上报后，在末尾用 ```hub_issue JSON 明确分类为 notify、self、user 或 approval，并写 reason。"
    "因权限、依赖、登录、MCP 或配置不满足而无法继续时，用 blocker=\"environment\" 并在 paths 列出需要的目录，"
    "不要把配置步骤写成需要用户决定的问题。"
    "L0/L1 不得升为 user 或 approval；L3 不得自动批准；问题不明确时不要默认 approval。"
    + SCHEDULE_HINT
)

_FENCE_RE = re.compile(r"```[ \t]*hub_issue[^\n]*\n(.*?)```", re.S | re.I)
_LEVELS = {"L0", "L1", "L2", "L3"}
_CHOICES = {"notify", "self", "user", "approval"}
_BLANK = {"无", "没有", "暂无", "none", "n/a", "未知", "不清楚", "不明确"}
_LEVEL_OF = {"notify": "L0", "self": "L1", "user": "L2", "approval": "L3"}
# 阻塞原因（与级别分开）：待业务决策、待操作授权、待环境配置、执行异常
BLOCKERS = ("decision", "approval", "environment", "execution")


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _known(value: str) -> bool:
    return bool(value) and value.strip("。．.、 ").lower() not in _BLANK


def _strings(value) -> list[str]:
    rows = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    found: list[str] = []
    for item in rows:
        text = _text(item)
        if text and text not in found:
            found.append(text)
        if len(found) == 20:
            break
    return found


def _flag(value) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false", "yes", "no", "1", "0"}:
        return value.strip().lower() in {"true", "yes", "1"}
    return None


def restore_kiro_blocks(text: str) -> str:
    """Kiro 渲染 Markdown 时去掉围栏。只恢复独占一行的标记及其完整 JSON。"""
    out, start = [], 0
    for match in re.finditer(r"(?im)^[ \t]*hub_issue[ \t]*\n\s*(?=[{\[])", text):
        if match.start() < start:
            continue
        try:
            _, end = json.JSONDecoder().raw_decode(text, match.end())
        except (ValueError, RecursionError):
            continue
        out.extend((text[start:match.start()], "```hub_issue\n", text[match.end():end], "\n```\n"))
        start = end
    return "".join(out) + text[start:]


def _rows(text: str) -> list[dict]:
    found: list[dict] = []
    for block in _FENCE_RE.findall(text or ""):
        try:
            data = json.loads(block)
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and isinstance(data.get("issues"), list):
            data = data["issues"]
        rows = data if isinstance(data, list) else [data]
        found.extend(row for row in rows if isinstance(row, dict))
    return found


def _lead_action(level: str, requested: str, clear: bool) -> str:
    """approval 只表示待审批。不明确、未标明 L3，或 L0/L1，都不能变成批准。"""
    if level == "L0":
        return "notify"
    if level == "L1":
        return "notify" if requested == "notify" else "self"
    if level == "L3":
        return "approval"
    if not clear:
        return "notify" if requested == "notify" else "self"
    if level == "L2":
        return requested if requested in {"notify", "self", "user"} else "user"
    if requested in {"notify", "self", "user"}:
        return requested
    return "self"


def _blocking(level: str, action: str, raw) -> bool:
    parsed = _flag(raw)
    if level in {"L0", "L1"} or action in {"notify", "self"}:
        return False
    if action == "approval" or level == "L3":
        return True
    if parsed is not None:
        return parsed
    return action == "user"


def _one(raw: dict, *, lead: bool) -> dict | None:
    question = _text(raw.get("question"))
    if not _known(question):
        return None
    evidence, reason = _text(raw.get("evidence")), _text(raw.get("reason"))
    level = _text(raw.get("level")).upper()
    level = level if level in _LEVELS else ""
    requested = _text(raw.get("action") or raw.get("classification")).lower()
    requested = requested if requested in _CHOICES else ""
    if lead:
        if not _known(reason):
            if level != "L3":
                return None
            reason = "操作风险尚未说明，请先向主控追问。"
        action = _lead_action(level, requested, _known(evidence) and _known(reason))
        level = level or _LEVEL_OF[action]
    else:
        action, level = "report", level or "L1"
    return {
        "question": question, "evidence": evidence, "tried": _text(raw.get("tried")),
        "impact": _text(raw.get("impact")), "recommendation": _text(raw.get("recommendation")),
        "options": _strings(raw.get("options")), "blocking": _blocking(level, action, raw.get("blocking")),
        "level": level, "action": action, "reason": reason, "unit_ids": _strings(raw.get("unit_ids")),
        **({"blocker": _text(raw.get("blocker")).lower()} if _text(raw.get("blocker")).lower() in BLOCKERS else {}),
        **({"paths": _strings(raw.get("paths"))} if raw.get("paths") else {}),
    }


def _identity(question: str) -> str:
    return re.sub(r"\s+", " ", question).casefold()


def parse(text: str, *, lead: bool = False) -> list[dict]:
    """提取 hub_issue 并按问题去重。后出现的记录覆盖先前字段，unit_ids 合并。"""
    return classify(_rows(text), lead=lead)


def classify(rows, *, lead):
    chosen: dict[str, dict] = {}
    order: list[str] = []
    for raw in rows:
        item = _one(raw, lead=lead)
        if not item:
            continue
        key = _identity(item["question"])
        if key not in chosen:
            order.append(key)
        else:
            previous = chosen[key]
            units = _strings([*previous["unit_ids"], *item["unit_ids"]])
            if previous["level"] > item["level"] and previous["action"] in ("user", "approval"):
                item = previous
            item["unit_ids"] = units
        chosen[key] = item
    return [chosen[key] for key in order]
