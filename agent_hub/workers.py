"""每个 worker 的命令行拼装和输出解析。新增 worker 只需要改这个文件。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from .config import Settings

Worker = Literal["kiro", "dsh", "workbuddy"]
WORKERS: tuple[str, ...] = ("kiro", "dsh", "workbuddy")
# 主控 agent 通过 MCP 只能派发这些 worker（不能再派给 kiro，防止递归）
SUB_WORKERS: tuple[str, ...] = ("dsh", "workbuddy")
KIRO_AGENT = "orchestrator"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")

REPORT_FOOTER = """

---
完成后请按以下格式汇报（这段汇报会被主控 agent 读取）：
1. 结论：完成 / 部分完成 / 失败
2. 改动的文件列表
3. 执行过的验证命令及结果
4. 遗留问题或需要主控决定的事项
"""


def kiro_prompt(task: str, project_dir: str) -> str:
    """Kiro 在 workspace 根目录运行（为了加载 .kiro），目标项目目录通过 prompt 告诉它。"""
    return (
        f"目标项目目录：{project_dir}\n"
        "（你运行在 workspace 根目录。派发给 worker 时，cwd 传目标项目目录或其中的子目录；"
        "只修改目标项目目录内的文件。）\n\n"
        f"用户任务：\n{task.strip()}\n"
    )


def dsh_model_patch(settings: Settings) -> Path:
    """写出（或复用）一个 dsh patch 文件，把 agent-default-model 设为 settings.dsh_model。"""
    provider, model = settings.dsh_model.split("/", 1)  # 已由 config.validate 校验格式
    path = settings.home / "dsh-patches" / f"{provider}__{model}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = [{"id": "agent-default-model", "name": "@deepseek-ai/dsh-agent-default-model",
              "config": {"provider": provider, "model": model}}]
    path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def build_command(worker: str, prompt: str, settings: Settings) -> tuple[list[str], str | None]:
    """返回 (argv, stdin 文本)。全部用 argv 列表执行，不经过 shell。"""
    if worker == "kiro":
        # 汇报格式写在 orchestrator agent 的 prompt 里，这里不再追加 REPORT_FOOTER。
        # 工具权限由 .kiro/agents/orchestrator.json 控制，不使用 --trust-all-tools。
        argv = [*settings.kiro_cmd, "chat", "--no-interactive", "--agent", KIRO_AGENT, "--wrap", "never"]
        if settings.kiro_model:
            argv += ["--model", settings.kiro_model]
        return [*argv, prompt], None
    full_prompt = prompt.rstrip() + REPORT_FOOTER
    if worker == "dsh":
        # dsh headless：执行一个任务，最终回答打印到 stdout 后退出；退出码 0 表示成功。
        # dsh_model 不为空时，用 --patch 叠加一层只改默认模型的配置，不动用户的 cordis.patch.yml
        patch = [] if not settings.dsh_model else ["--patch", str(dsh_model_patch(settings))]
        return [*settings.dsh_cmd, "--profile", "headless", *patch, full_prompt], None
    if worker == "workbuddy":
        # codebuddy -p：非交互模式，prompt 走 stdin，避免超长参数；json 输出便于解析。
        argv = [
            *settings.wb_cmd,
            "-p",
            "--output-format",
            "json",
            "--permission-mode",
            settings.wb_permission_mode,
        ]
        if settings.wb_model:
            argv += ["--model", settings.wb_model]
        return argv, full_prompt
    raise ValueError(f"未知 worker: {worker}，可选值: {', '.join(WORKERS)}")


def _wb_result(data) -> dict | None:
    """从 codebuddy 的输出里找最终结果：可能是单个对象，也可能是消息数组（完整版 CLI）。"""
    items = data if isinstance(data, list) else [data]
    for item in reversed(items):
        if isinstance(item, dict) and "result" in item:
            extra = {k: item[k] for k in ("is_error", "session_id", "total_cost_usd", "num_turns") if k in item}
            return {"text": str(item["result"]), "extra": extra}
    return None


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text).replace("\r", "")


def parse_output(worker: str, stdout: str) -> dict:
    """把 worker 的原始输出整理成 {text, extra}。解析失败时原样返回文本。"""
    if worker == "kiro":
        text = strip_ansi(stdout)
        # Kiro 的输出里先是工具调用过程，最终汇报以 “## 结论” 开头（orchestrator agent 规定的格式）
        idx = text.rfind("## 结论")
        if idx != -1:
            report = text[idx:]
            return {"text": report.strip(), "extra": {"report_found": True}}
        return {"text": text, "extra": {"report_found": False}}
    if worker == "workbuddy":
        try:
            parsed = _wb_result(json.loads(stdout))
            if parsed:
                return parsed
        except json.JSONDecodeError:
            pass
        for line in reversed(stdout.strip().splitlines()):
            try:
                parsed = _wb_result(json.loads(line))
            except json.JSONDecodeError:
                continue
            if parsed:
                return parsed
    return {"text": stdout, "extra": {}}
