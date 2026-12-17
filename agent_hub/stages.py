"""可选的双阶段模式：规划者只读分析项目、输出可验证的执行计划后退出，Hub 再启动监工按计划调度。

角色：规划者（planner，Codex 或百炼，只读）→ 监工（主控：Kiro / Codex / 百炼）→ 执行者（监工派发的 Worker）
→ 裁判（独立审查）。不传 planner 或传 none 时保持原来的单阶段主控模式。
"""
from __future__ import annotations

import json
import re

from .codex import command as codex_command

PLANNERS = ("codex", "claude")
PLANNER_CHOICES = ("none", "auto", *PLANNERS)
PLAN_TAG = "Agent Hub 规划者"
MAX_STEPS = 30
JSON_BLOCK_RE = re.compile(r"```json\s*(.*?)\s*```", re.S)
NAMES = {"kiro": "Kiro", "codex": "Codex", "claude": "claude-bailian", "dsh": "DSH", "workbuddy": "WorkBuddy",
         "auto": "自动选择"}


def planner_prompt(task: str, cwd: str, controller: str, preferred: str, reviewer: str) -> str:
    return (
        f"你是 {PLAN_TAG}，只负责规划。目标项目目录：{cwd}。\n"
        "只读：可以阅读文件和 Git 记录，不修改、不创建任何文件，不运行会写文件的命令，不派发任务，不提交。\n"
        f"规划完成后直接结束。Hub 随后启动监工 {NAMES.get(controller, controller)} 按计划调度执行者 "
        f"{NAMES.get(preferred, preferred)}，最后由裁判 {NAMES.get(reviewer, reviewer)} 独立终审。\n"
        "每一步都要写出可执行的验收命令或可检查的结果。最后输出且只在最后输出一个 ```json 代码块，格式：\n"
        '{"summary": "一句话方案", "steps": [{"id": "S1", "title": "要做的事", "owner": "auto|dsh|codex|workbuddy|claude",'
        ' "files": ["相对路径"], "depends_on": [], "acceptance": "验收命令或检查方法"}],'
        ' "acceptance": ["整体验收命令"], "risks": ["风险或需要用户决定的事项"]}\n\n'
        f"用户任务：\n{task.strip()}\n"
    )


def _strings(value, limit: int = 20) -> list[str] | None:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(x, str) for x in value):
        return None
    return [x.strip() for x in value if x.strip()]


def parse_plan(text: str) -> tuple[dict | None, str]:
    """取规划输出里最后一个 ```json 代码块并校验。返回 (计划, 错误原因)。"""
    blocks = JSON_BLOCK_RE.findall(text or "")
    if not blocks:
        return None, "没有找到 ```json 执行计划"
    try:
        data = json.loads(blocks[-1])
    except (ValueError, RecursionError):
        return None, "执行计划不是合法的 JSON"
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list) or not data["steps"]:
        return None, "执行计划缺少 steps"
    if len(data["steps"]) > MAX_STEPS:
        return None, f"执行计划最多 {MAX_STEPS} 步"
    steps, seen = [], set()
    for n, raw in enumerate(data["steps"], 1):
        if not isinstance(raw, dict):
            return None, f"第 {n} 步格式无效"
        sid = str(raw.get("id") or f"S{n}").strip()
        title = raw.get("title")
        check = raw.get("acceptance")
        if not isinstance(title, str) or not title.strip():
            return None, f"第 {n} 步缺少 title"
        if not isinstance(check, str) or not check.strip():
            return None, f"第 {n} 步缺少可验证的 acceptance"
        depends, files = _strings(raw.get("depends_on")), _strings(raw.get("files"), 50)
        if depends is None or files is None or sid in seen:
            return None, f"第 {n} 步的 id、depends_on 或 files 无效"
        if any(d not in seen for d in depends):
            return None, f"第 {n} 步依赖了不存在或后面的步骤"
        seen.add(sid)
        owner = raw.get("owner") if raw.get("owner") in ("auto", "dsh", "codex", "workbuddy", "claude") else "auto"
        steps.append({"id": sid, "title": title.strip(), "owner": owner, "files": files,
                      "depends_on": depends, "acceptance": check.strip()})
    acceptance, risks = _strings(data.get("acceptance")), _strings(data.get("risks"))
    if acceptance is None or risks is None:
        return None, "acceptance 或 risks 应为字符串数组"
    summary = data.get("summary") if isinstance(data.get("summary"), str) else ""
    return {"summary": summary.strip(), "steps": steps, "acceptance": acceptance, "risks": risks}, ""


def brief(plan: dict, planner_id: str, planner: str) -> str:
    """附在监工首条指令后的执行计划。"""
    lines = [f"Hub 已完成规划阶段（规划者 {NAMES.get(planner, planner)}，任务 {planner_id}，只读）。"
             "你是监工：按下面的执行计划调度子任务并逐项验收。计划与项目实际不符时以实际为准，在汇报里说明偏离和原因。",
             "", "执行计划："]
    if plan.get("summary"):
        lines.append(f"方案：{plan['summary']}")
    for s in plan["steps"]:
        extra = [f"建议执行者 {s['owner']}"]
        if s["depends_on"]:
            extra.append("依赖 " + ", ".join(s["depends_on"]))
        if s["files"]:
            extra.append("文件 " + ", ".join(s["files"]))
        lines.append(f"- [{s['id']}] {s['title']}（{'；'.join(extra)}）验收：{s['acceptance']}")
    if plan["acceptance"]:
        lines += ["", "整体验收："] + [f"- {x}" for x in plan["acceptance"]]
    if plan["risks"]:
        lines += ["", "风险和待决事项："] + [f"- {x}" for x in plan["risks"]]
    return "\n".join(lines)


def command(worker: str, settings, prompt: str) -> tuple[list[str], str]:
    """规划者的只读命令：不挂 Hub MCP 工具，不能写文件、不能派发。prompt 走 stdin。"""
    if worker == "codex":
        argv, _ = codex_command(settings, "")
        argv[argv.index("--sandbox") + 1] = "read-only"
        argv[-1:] = ["--skip-git-repo-check", "-"]  # 只读规划不要求 Git 仓库
        return argv, prompt
    if worker == "claude":
        tools = ["Read", "Glob", "Grep"]
        argv = [*settings.claude_cmd, "-p", "--output-format", "json", "--permission-mode", "dontAsk",
                "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {}}),
                "--tools", ",".join(tools), "--allowedTools", *tools]
        if settings.claude_model:
            argv += ["--model", settings.claude_model]
        return argv, prompt
    raise ValueError(f"不支持的规划者: {worker}")
