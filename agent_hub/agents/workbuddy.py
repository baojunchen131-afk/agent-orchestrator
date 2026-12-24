"""WorkBuddy（CodeBuddy CLI）适配器：非交互命令、JSON 结果解析（Plan2 C2）。

`result` 也被百炼（Claude Code 兼容输出）复用。
"""
from __future__ import annotations

import json
from pathlib import Path

from .base import Adapter, Capabilities, Parsed, Prepared
from .common import REPORT_FOOTER, git_add_dirs


def result(data) -> dict | None:
    """从 codebuddy 的输出里找最终结果：可能是单个对象，也可能是消息数组（完整版 CLI）。"""
    items = data if isinstance(data, list) else [data]
    for item in reversed(items):
        if isinstance(item, dict) and "result" in item:
            extra = {k: item[k] for k in ("is_error", "session_id", "total_cost_usd", "num_turns") if k in item}
            if isinstance(item.get("usage"), dict):
                usage = item["usage"]
                extra["usage"] = {"input_tokens": usage.get("input_tokens", 0),
                                  "output_tokens": usage.get("output_tokens", 0),
                                  "cached_input_tokens": usage.get("cache_read_input_tokens", 0)}
            return {"text": str(item["result"]), "extra": extra}
    return None


def command(prompt: str, settings, cwd: Path | None = None) -> tuple[list[str], str | None]:
    """返回 (argv, stdin)。prompt 走标准输入，避免超长参数。"""
    full_prompt = prompt.rstrip() + REPORT_FOOTER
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
    extra = git_add_dirs(cwd, settings)
    if extra:
        argv += ["--add-dir", *extra]
    return argv, full_prompt


def parse(stdout: str) -> dict:
    """整理成 {text, extra}：单个结果对象、消息数组或日志后的最后一行 JSON。"""
    try:
        parsed = result(json.loads(stdout))
        if parsed:
            return parsed
    except json.JSONDecodeError:
        pass
    for line in reversed(stdout.strip().splitlines()):
        try:
            parsed = result(json.loads(line))
        except json.JSONDecodeError:
            continue
        if parsed:
            return parsed
    return {"text": stdout, "extra": {}}


class WorkBuddyAdapter(Adapter):
    name, label, command_field = "workbuddy", "WorkBuddy", "wb_cmd"
    capabilities = Capabilities(worker=True, model_per_task=True, session_ids=True, reports_usage=True)
    model_field = "wb_model"
    prepare_roles = ("worker",)

    def failure(self, parsed, result, meta, task_dir):
        if result["status"] == "succeeded" and parsed["extra"].get("is_error") is True:
            reason = parsed["text"].strip()[:1000] or "CLI 返回错误标记"
            result.update(status="failed", error=f"{meta['worker']} 执行失败：{reason}")

    def prepare(self, prompt, settings, *, role="worker", cwd=None, **options) -> Prepared:
        self.check_role(role)
        argv, stdin = command(prompt, settings, cwd)
        return Prepared(argv=argv, stdin=stdin)

    def parse_result(self, stdout) -> Parsed:
        parsed = parse(stdout)
        return Parsed(text=parsed["text"], extra=parsed["extra"])
