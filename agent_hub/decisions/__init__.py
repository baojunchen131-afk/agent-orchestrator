"""从主控汇报里提取真正需要用户决定的事项。

只排除明确的产物清理和环境提示。授权、选择，以及夹有其他决策的混合事项保留。
临时目录、临时文件这类环境词本身不算排除理由。
"""
from __future__ import annotations

import json
import re

REPORT_HUMAN_RE = re.compile(r"##\s*需要用户决定的事项\s*\n(.*?)(?=\n##\s|\Z)", re.S)
_ITEM_RE = re.compile(r"^(?:[-*•]|\d+[.)、])\s+(.*)")
_SPLIT_RE = re.compile(r"[\n。；;，,：:、]+")
_ARTIFACT_RE = re.compile(
    r"__pycache__|\.pytest_cache|\.mypy_cache|node_modules|\.DS_Store|\.pyc\b", re.I)
_TEMP_RE = re.compile(r"临时目录|临时文件|tmp[a-z0-9_]{4,}/", re.I)
_ENV_RE = re.compile(
    r"(?:审查|验收)?环境(?:里|中)?无法(?:实际)?运行"
    r"|权限(?:模式|规则)?(?:拒绝|拦)|被(?:沙箱|权限规则)拦"
    r"|don't-ask|dontAsk|无法实际执行|未能实际执行|静态推演", re.I)
_CLEAN_RE = re.compile(r"删|清理|清除|移除|去掉")
# “还是不/被/没/无法”多半是“仍然”，不是二选一
_KEEP_RE = re.compile(r"[?？]|是否|允许|授权|批准|确认|同意|决定|确定|可否|能否|可选|取舍|方案|选择|怎么|哪个|哪种|需要你定|还是(?!被|没|不|无法)")
_EMPTY = {"无", "没有", "暂无", "none"}
# 验收结果块不是待办：Markdown 围栏，或 Kiro 渲染后独占一行的 hub_acceptance 紧跟 JSON
_ACCEPT_FENCE_RE = re.compile(r"^[ \t]*```[ \t]*hub_acceptance[^\n]*\n.*?^[ \t]*```[ \t]*$", re.S | re.I | re.M)
_ACCEPT_BARE_RE = re.compile(r"^[ \t]*hub_acceptance(?:[ \t]+json)?[ \t]*\n\s*(?=[{\[])", re.I | re.M)
_DECODER = json.JSONDecoder()
# “无”后紧接的一行说明：L1 问题已由主控归类为 self、不需要用户处理。整行须以此收尾
_SELF_DONE_RE = re.compile(
    r"[^\n]*\bL1\b[^\n]*(?:归类为|归为|分类为|判定为)\s*`?self`?[，,。；;\s]*"
    r"(?:不需要|无需|不用|不必)用户(?:处理|决定|介入|操作)[。.！!]?\s*", re.I)


def _strip_acceptance(text: str) -> str:
    """去掉 hub_acceptance 块。裸块只在 JSON 能完整解析时去掉，前后文字原样保留。"""
    text = _ACCEPT_FENCE_RE.sub("", text)
    out, pos = [], 0
    for m in _ACCEPT_BARE_RE.finditer(text):
        if m.start() < pos:
            continue
        try:
            data, end = _DECODER.raw_decode(text, m.end())
        except ValueError:
            continue
        if not (isinstance(data, dict) and isinstance(data.get("items"), list)):
            continue
        out.append(text[pos:m.start()])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _noise(part: str) -> bool:
    if _KEEP_RE.search(part):
        return False
    if _ENV_RE.search(part):
        return True
    if _ARTIFACT_RE.search(part):
        return bool(_CLEAN_RE.search(part) or re.search(r"发现|生成|未跟踪|残留", part)
                    or _ARTIFACT_RE.fullmatch(part.strip(" `/")))
    return bool(_TEMP_RE.search(part) and _CLEAN_RE.search(part))


def is_decision(text: str) -> bool:
    return any(part.strip() and not _noise(part) for part in _SPLIT_RE.split(text or ""))


def _empty_item(text: str) -> bool:
    return text.strip().strip("。．.、 ").lower() in _EMPTY


def report_human_items(report: str) -> list[str]:
    """“需要用户决定的事项”的条目。无、没有、暂无（含列表）返回空。"""
    from ..issues import _FENCE_RE
    found = REPORT_HUMAN_RE.search(_strip_acceptance(_FENCE_RE.sub("", report or "")))
    if not found:
        return []
    body = found.group(1).strip()
    # Kiro 有时将“无”附上已确认的结论，随后输出仅含通知的 JSON。
    confirmed = re.fullmatch(
        r"(?:[-*]\s*)?无(?:[（(]已确认[：:]([^（）()\n]+)[）)])?。?"
        r"(?:\s*\nhub_issue(?:[ \t]+JSON)?\s*\n(\{.*\}))?", body, re.S | re.I)
    if confirmed:
        try:
            note = json.loads(confirmed[2]) if confirmed[2] else {}
        except (ValueError, RecursionError):
            note = None
        if isinstance(note, dict) and (not confirmed[2] or (
                set(note) == {"category","reason"} and note["category"] == "notify"
                and isinstance(note["reason"], str))):
            summary = (confirmed[1] or "") + note.get("reason", "")
            if not _KEEP_RE.search(summary.replace("已确认", "").replace("已按用户确认的", "")) and not re.search(r"审批|请|吗|待定|需用户", summary):
                return []
    items: list[str] = []
    for ln in body.splitlines():
        if not ln.strip():
            continue
        # “无”后的说明（Kiro 可能插入空行）：L1 已归类 self、不需用户处理。含请求词的不丢
        if (items and _empty_item(items[-1]) and not _ITEM_RE.match(ln)
                and not _KEEP_RE.search(ln) and not re.search(r"审批|请|吗|呢", ln)
                and _SELF_DONE_RE.fullmatch(ln.strip())):
            continue
        # “无”之后的无上报说明不构成决策。混合了其他请求的句子仍保留。
        if (items and _empty_item(items[-1]) and not _KEEP_RE.search(ln)
                and all(re.fullmatch(r"(?:[^，。；,;]*?(?:没有|未|无)(?:上报问题|上报事项| *hub_issues|需要分类的条目))",
                                     part.strip()) for part in _SPLIT_RE.split(ln) if part.strip())):
            continue
        top = _ITEM_RE.match(ln)
        if top or not items:
            items.append((top.group(1) if top else ln).strip())
        else:
            items[-1] += "\n" + ln.strip()
    return [item for item in _group_fields(items) if not _empty_item(item) and is_decision(item)]


_FIELDS = {"是什么": "question", "问题": "question", "决策事项": "question",
           "为什么要你定": "reason", "原因": "reason", "理由": "reason", "为什么": "reason",
           "选项": "options", "可选方案": "options", "建议": "recommendation", "推荐方案": "recommendation"}
_FIELD = re.compile(r"^(?:\*\*)?(" + "|".join(_FIELDS) + r")(?:\*\*)?\s*[:：](?:\*\*)?\s*(.*)", re.S)
_OPTION = re.compile(r"^([A-Z])(?:[（(](?:建议|推荐)[）)])?[.、:：)]\s*(.+)")


def _group_fields(items):
    """仅归并同一问题紧随的字段。普通列表项、重复字段或下一问开始新条目。"""
    group = []
    seen = set()
    for item in items:
        match = _FIELD.match(item)
        field = _FIELDS[match[1]] if match else None
        if not field or field in seen or field == "question":
            if group:
                yield "\n".join(group)
            group, seen = [], set()
        if field == "question" or group:
            group.append(item)
            seen.add(field)
        else:
            yield item
    if group:
        yield "\n".join(group)


def report_fields(text):
    """把有明确标签的汇报转成决策卡字段，无法识别的正文仍保留。"""
    fields = {}
    current = None
    for line in text.splitlines():
        match = _FIELD.match(line)
        if match:
            current = _FIELDS[match[1]]
            if current in fields:
                return {}
            fields[current] = match[2]
        elif current:
            fields[current] += "\n" + line
        else:
            return {}
    if not fields.get("question") or len(fields) < 2:
        return {}
    if "options" in fields:
        # 只将明确标号的方案做成按钮，后续脚本和交接摘要不能作为答复提交。
        options = []
        for line in fields["options"].strip().splitlines():
            option = re.sub(r"^[-*•]\s+", "", line.strip())
            if not _OPTION.match(option):
                if not options:
                    return {}
                break
            options.append(option)
        fields["options"] = options
    return fields


def same_report_issue(fields, issue):
    """允许主控改写问题，但要求选项逐项对应且问题有共同主题。"""
    question = fields["question"]
    if question == issue["question"]:
        return True
    left, right = fields.get("options", []), issue.get("options") or []
    if len(left) < 2 or len(left) != len(right):
        return False

    def pairs(text):
        clean = re.sub(r"\W+", "", text.casefold())
        return set(zip(clean, clean[1:]))

    topic = pairs(question + " " + fields.get("reason", ""))
    if len(topic & pairs(issue["question"] + " " + issue.get("reason", ""))) < 4:
        return False
    for a, b in zip(left, right):
        x, y = _OPTION.match(a), _OPTION.match(b)
        if not x or not y or x[1] != y[1] or not pairs(x[2]) & pairs(y[2]):
            return False
    return True


# ---------- Plan3 A1/A2：结构化优先、阻塞原因 ----------

_ASK_RE = re.compile(r"[？?]|^(?:是否|要不要|能否|可否|请(?:确认|选择|决定|审批))|(?:还是|或者).+[？?]\s*$")
_ENV_BLOCK_RE = re.compile(r"可写(?:范围|目录)|写入?权限|权限不足|无权|未登录|登录|缺少依赖|依赖|MCP|代理|模型配置|沙箱|配置后重新派发|新建.*任务")
_ABS_PATH_RE = re.compile(r"(?<![\w.])(/(?:[\w.\-]+/)*[\w.\-]+)")


_APPROVE_RE = re.compile(r"(?<![已经])(?:授权|批准|审批|许可|同意|决定|选择|确认)")
_FENCED_RE = re.compile(r"```.*?(?:```|$)", re.S)


def _plain_lines(text: str) -> list[str]:
    text = _FENCED_RE.sub("", text or "")  # 代码块（脚本、交接摘要）不参与判断
    return [re.sub(r"[*`_#>]+", "", ln).strip(" -•\t") for ln in text.splitlines() if ln.strip()]


def explicit_question(text: str) -> bool:
    """结构化记录已存在时，自然语言汇报里只有明确的问句或授权请求才可能是漏报的独立问题。

    任一行（代码块除外）是问句，或提出授权 / 批准 / 决定 / 选择请求即算；“已批准”“已确认”等陈述不算。
    说明、设置步骤、路径、脚本和交接摘要不是问题。
    """
    return any(_ASK_RE.search(ln) or _APPROVE_RE.search(ln) for ln in _plain_lines(text))


def blocker_of(issue: dict, needs_human: bool = False) -> str | None:
    """阻塞原因。结构化 blocker 优先；L3 / approval 为待操作授权，user 为待业务决策。

    主控标为 notify / self 但仍要求人工处理时，只有内容明确指向权限、依赖、登录或配置才视为待环境配置，
    其余 notify / self 不生成待办（不被自然语言汇报重新升级）。
    """
    # L3 / approval 永远是待操作授权：配置变化不能代替明确授权
    if issue.get("level") == "L3" or issue.get("action") == "approval":
        return "approval"
    if issue.get("blocker"):
        return issue["blocker"]
    if issue.get("action") == "user":
        return "decision"
    text = " ".join(str(issue.get(k) or "") for k in ("question", "evidence", "impact"))
    if needs_human and issue.get("action") == "notify" and _ENV_BLOCK_RE.search(text):
        return "environment"
    return None


def issue_paths(issue: dict) -> list[str]:
    """问题里点名的绝对路径（去重，按出现顺序），用于权限预检与差异展示。"""
    found = list(issue.get("paths") or [])
    for key in ("question", "evidence", "recommendation", "impact"):
        for path in _ABS_PATH_RE.findall(str(issue.get(key) or "")):
            path = path.rstrip(".")
            if path not in found and path.count("/") >= 2:
                found.append(path)
    return found[:20]


def needs_human(report: str, items: list[dict]) -> bool:
    """主控收尾时是否需要人工处理，与待办聚合（intervention._questions）同一规则。

    有 user / approval / 待环境配置的结构化记录即需要；有结构化记录时汇报正文只有明确的问句或授权请求才算；
    没有结构化记录时沿用旧规则（汇报中“需要用户决定的事项”有内容即算）。
    """
    if any(blocker_of(i, True) for i in items):  # notify / self 只在指向权限、依赖、登录或配置时阻塞
        return True
    covered = {" ".join(i["question"].casefold().split()) for i in items}
    texts = report_human_items(report)
    if items:
        texts = [t for t in texts if explicit_question(t) and " ".join(t.casefold().split()) not in covered]
    return bool(texts)
