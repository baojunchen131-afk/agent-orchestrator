"""DSH（DeepSeek Harness）适配器：headless 命令、--json 事件解析、按任务指定模型（Plan2 C2）。"""
from __future__ import annotations

import json
from pathlib import Path

from .base import Adapter, Capabilities, Parsed, Prepared
from .common import REPORT_FOOTER, git_add_dirs


def model_patch(settings) -> Path:
    """写出（或复用）一个 dsh patch 文件，把 agent-default-model 设为 settings.dsh_model。"""
    provider, model = settings.dsh_model.split("/", 1)  # 已由 config.validate 校验格式
    path = settings.home / "dsh-patches" / f"{provider}__{model}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = [{"id": "agent-default-model", "name": "@deepseek-ai/dsh-agent-default-model",
              "config": {"provider": provider, "model": model}}]
    path.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def read_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(e, dict) and "type" in e:
                events.append(e)
    return events


def event_text(e: dict) -> str:
    """把一条 dsh 事件转成给人看的一行（实时日志用）；不需要显示的返回空串。"""
    t = e.get("type")
    if t == "session":
        return f"[会话 {e.get('sessionId', '')}]\n"
    if t == "text":
        return str(e.get("text", ""))
    if t == "final":
        return ""  # 和前面的 text 事件重复
    if t == "thinking":
        return f"\n[思考] {str(e.get('text', '')).strip()}\n"
    if t == "status":
        phase = e.get("phase", "")
        if phase == "turn_end":
            return f"\n[第 {e.get('turn')} 轮结束：{(e.get('reason') or {}).get('kind', '')}]\n"
        return ""
    body = json.dumps({k: v for k, v in e.items() if k != "type"}, ensure_ascii=False)
    return f"\n[{t}] {body[:300]}\n"


def command(prompt: str, settings, cwd: Path | None = None) -> tuple[list[str], str | None]:
    """返回 (argv, stdin)。prompt 作为最后一个参数传入。"""
    full_prompt = prompt.rstrip() + REPORT_FOOTER
    # dsh headless：执行一个任务，最终回答打印到 stdout 后退出；退出码 0 表示成功。
    # dsh_model 不为空时，用 --patch 叠加一层只改默认模型的配置，不动用户的 cordis.patch.yml
    patch = [] if not settings.dsh_model else ["--patch", str(model_patch(settings))]
    # --json：输出逐行事件（session / text / status / final），能拿到会话 id，最终回答在 final 事件里
    add_dirs = [a for d in git_add_dirs(cwd, settings) for a in ("--add-dir", d)]
    return [*settings.dsh_cmd, "--profile", "headless", *patch, "--json", *add_dirs, full_prompt], None


def parse(stdout: str) -> dict:
    """把 --json 事件流整理成 {text, extra}；旧任务是纯文本输出。"""
    events = read_events(stdout)
    if not events:
        return {"text": stdout, "extra": {}}  # 旧任务是纯文本输出
    sid = next((e.get("sessionId") for e in events if e.get("sessionId")), "")
    final = next((e for e in reversed(events) if e.get("type") == "final"), None)
    text = str(final.get("text", "")) if final else "".join(
        str(e.get("text", "")) for e in events if e.get("type") == "text")
    extra = {"session_id": sid} if sid else {}
    if final and (final.get("reason") or {}).get("kind") not in (None, "completed"):
        extra["finish_reason"] = final["reason"]["kind"]
    steps = [e.get("usage") for e in events if e.get("phase") == "step_end" and isinstance(e.get("usage"), dict)]
    if steps:
        extra["usage"] = {key: sum(step.get(raw, 0) or 0 for step in steps) for key, raw in
                          (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens"),
                           ("cached_input_tokens", "cacheReadTokens"))}
    return {"text": text, "extra": extra}


class DshAdapter(Adapter):
    name, label, command_field = "dsh", "DSH", "dsh_cmd"
    capabilities = Capabilities(worker=True, model_per_task=True, session_ids=True, reports_usage=True)
    model_field = "dsh_model"
    prepare_roles = ("worker",)
    live_tail_chars = 6000  # 事件流较长，取更多尾部再转换
    event_stream = True

    def event_text(self, e):
        return event_text(e)

    def failure(self, parsed, result, meta, task_dir):
        if result["status"] == "succeeded" and parsed["extra"].get("finish_reason") == "error":
            reason = parsed["text"].strip()[:1000] or "CLI 返回错误标记"
            result.update(status="failed", error=f"{meta['worker']} 执行失败：{reason}")

    def live_text(self, tail):
        if "\"type\"" not in tail:
            return tail
        return "".join(event_text(e) for e in read_events(tail))[-1500:]

    def prepare(self, prompt, settings, *, role="worker", cwd=None, **options) -> Prepared:
        self.check_role(role)
        argv, stdin = command(prompt, settings, cwd)
        return Prepared(argv=argv, stdin=stdin)

    def parse_result(self, stdout) -> Parsed:
        parsed = parse(stdout)
        return Parsed(text=parsed["text"], extra=parsed["extra"])
