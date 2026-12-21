"""自动路由的临时避让：同项目同 worker 最近一次已结束执行若有明确的额度/限流/登录/网络故障证据，冷却一段时间。

只读本地任务记录（meta.json / result.json / 日志尾部），不发请求、不写文件、不重放任何操作。
返回的原因只含分类和剩余时间，不带任何日志原文。
"""
import json
import os
import re
import time
from pathlib import Path

# 分类 -> (中文说明, 冷却秒数)；按优先级排列：额度耗尽常伴随 429，需先判
COOLDOWN = {
    "quota": ("额度耗尽", 1800),
    "login": ("未登录或凭据失效", 900),
    "rate": ("被限流", 300),
    "network": ("网络故障", 180),
}
_PATTERNS = {
    "quota": re.compile(
        r"insufficient[_ ]quota|quota (?:exceeded|exhausted)|exceeded your (?:current )?quota|usage limit"
        r"|credit balance is too low|out of credits|payment required|(?:status|http|code)[ :=]*402\b"
        r"|余额不足|额度(?:已)?(?:用完|用尽|耗尽|不足)", re.I),
    "login": re.compile(
        r"authentication required|not (?:logged|signed) in|please (?:run )?/?login|login required"
        r"|invalid[_ ]api[_ ]key|incorrect api key|unauthori[sz]ed|(?:status|http|code)[ :=]*40[13]\b"
        r"|token (?:has )?expired|凭据无效|未登录", re.I),
    "rate": re.compile(
        r"rate[_ -]?limit|too many requests|throttlingexception|throttled|(?:status|http|code)[ :=]*429\b"
        r"|429 too many|请求过于频繁|限流", re.I),
    "network": re.compile(
        r"dispatch failure|error sending request|connection (?:reset|refused|closed|timed out)"
        r"|network is unreachable|temporary failure in name resolution|stream disconnected before completion"
        r"|request timed out|request_timeout|serviceunavailable|having trouble responding"
        r"|unexpected status 50[234]\b|getaddrinfo|ENOTFOUND|ECONNRESET|ECONNREFUSED|ETIMEDOUT"
        r"|网络中断|连不上服务|请检查网络连接", re.I),
}
# Hub/runner 自己写入 result.error 的可信前缀；其余 error 可能夹带模型或用户文本
_TRUSTED_ERRORS = ("worker 未登录", "Kiro 启动时连不上服务", "Kiro 网络中断", "执行超过")
# stderr 里只采信像 CLI 报错的行，避免把回显的用户文本、代码输出当证据
_ERROR_LINE = re.compile(
    r"^\s*(?:[✗×!]\s*)?(?:error|fatal|failed|exception|api error|错误|失败)\s*[:：\[(]|^\s*\[error\]"
    r"|^\s*(?:Kiro is having trouble|Reconnecting\.{3})", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ENDED = ("succeeded", "failed", "timeout")
_STDERR_BYTES, _STDOUT_BYTES, _STDERR_LINES = 6000, 64000, 15


def unavailable(settings, worker, cwd) -> str:
    """需暂避时返回简短中文原因，否则返回空字符串。任何读取异常都按可用处理。"""
    try:
        return _check(settings, worker, cwd, time.time())
    except Exception:  # noqa: BLE001 - 路由不能因为避让检查出错而失败
        return ""


def _check(settings, worker, cwd, now) -> str:
    root = Path(settings.home) / "tasks"
    if not worker or not root.is_dir():
        return ""
    project = _norm(cwd)
    horizon = now - max(s for _, s in COOLDOWN.values())
    runs = []
    for d in root.iterdir():
        res_file = d / "result.json"
        try:
            if not d.is_dir() or res_file.stat().st_mtime < horizon:
                continue  # 结束得太早，已过最长冷却
            meta = _load(d / "meta.json")
            result = _load(res_file)
        except (OSError, ValueError):
            continue
        if meta.get("worker") != worker or result.get("status") not in _ENDED:
            continue
        if project not in {_norm(meta.get("project") or ""), _norm(meta.get("cwd") or "")}:
            continue
        finished = result.get("finished_at")
        if isinstance(finished, (int, float)) and finished >= horizon:
            runs.append((finished, d, meta, result))
    for finished, d, meta, result in sorted(runs, key=lambda r: r[0], reverse=True):
        if result["status"] == "succeeded":
            return ""  # 之后已成功，视为恢复
        kind = _classify(d, meta, result)
        if not kind:
            continue  # 普通失败不算故障证据，也不代表已恢复
        label, cooldown = COOLDOWN[kind]
        left = finished + cooldown - now
        if left <= 0:
            return ""
        return f"{worker} 最近{label}，约 {max(1, round(left / 60))} 分钟后再试"
    return ""


def _classify(task_dir: Path, meta: dict, result: dict) -> str:
    prompt = " ".join(str(meta.get("prompt") or "").split()).lower()
    for text in _evidence(task_dir, meta, result):
        flat = " ".join(text.split())
        if not flat or (len(flat) >= 8 and flat.lower() in prompt):
            continue  # 和用户提示词重合，可能是回显
        for kind, pattern in _PATTERNS.items():
            if pattern.search(flat):
                return kind
    return ""


def _evidence(task_dir: Path, meta: dict, result: dict):
    """按可信度从高到低产出候选文本：结构化 error、CLI 结构化事件、stderr 尾部的报错行。"""
    error = str(result.get("error") or "")
    if error.startswith(_TRUSTED_ERRORS) or meta.get("worker") == "codex":
        yield error  # codex 的 error 来自 JSONL 的 turn.failed/error 事件
    if meta.get("worker") != "kiro":
        yield from _structured(_tail(task_dir / "stdout.log", _STDOUT_BYTES))
    tail = _tail(task_dir / "stderr.log", _STDERR_BYTES).rsplit("===== agent-hub：", 1)[-1]
    lines = [line for line in _ANSI.sub("", tail).replace("\r", "\n").splitlines() if line.strip()]
    for line in reversed(lines[-_STDERR_LINES:]):
        if _ERROR_LINE.search(line):
            yield line


def _structured(stdout: str):
    """只取 CLI 自己标记为错误的 JSON 事件里的字段，不看工具输出和普通回复。"""
    for line in reversed(stdout.splitlines()[-200:]):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in ("error", "turn.failed"):
            detail = event.get("error") or event
            yield str(detail.get("message") if isinstance(detail, dict) else detail)
        elif event.get("is_error") is True:
            for key in ("api_error_status", "error", "subtype", "result"):
                if event.get(key) not in (None, ""):
                    value = event[key]
                    yield f"status {value}" if key == "api_error_status" else str(value)
        elif kind == "final" and isinstance(event.get("reason"), dict):
            reason = event["reason"]
            if reason.get("kind") not in (None, "completed"):
                yield " ".join(str(reason.get(k) or "") for k in ("kind", "message", "error"))


def _tail(path: Path, size: int) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - size))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(path)
    return data


def _norm(path) -> str:
    if not path:
        return ""
    try:
        return str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError):
        return str(path)
