"""Local routing decisions. No model calls or inferred prices."""
import json
import re
import shutil
import secrets

from ..failover import unavailable

WORKERS = ("kiro", "dsh", "codex", "workbuddy", "claude")
CONTROLLERS = ("kiro", "codex", "claude")
ORDER_KEYS = ("code_order", "docs_order", "general_order", "controller_order")


def _workers():
    """内置与经 AGENT_HUB_AGENTS 注册的执行者。"""
    from ..agents import names
    return names()


def lead(meta):
    return meta.get("role") == "lead" or (not meta.get("role") and meta.get("worker") == "kiro")


def available(cmd):
    return bool(cmd and shutil.which(cmd[0]))


def load_config(settings):
    """读取 <home>/routing.json；文件不存在返回 None（保持内置路由）。格式错误抛 ValueError。"""
    path = settings.home / "routing.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"routing.json 无法解析: {exc}") from exc
    return validate(data)


def validate(data):
    """严格校验 routing.json 内容（文件加载与配置接口共用）。"""
    if not isinstance(data, dict):
        raise ValueError("routing.json 顶层必须是对象")
    unknown = sorted(set(data) - {*ORDER_KEYS, "weights"})
    if unknown:
        raise ValueError(f"routing.json 含未知字段: {', '.join(unknown)}")
    for key in ORDER_KEYS:
        if key not in data:
            continue
        allowed = CONTROLLERS if key == "controller_order" else _workers()
        order = data[key]
        if not isinstance(order, list) or not order or not all(isinstance(w, str) for w in order):
            raise ValueError(f"routing.json {key} 必须是非空字符串数组")
        bad = [w for w in order if w not in allowed]
        if bad:
            raise ValueError(f"routing.json {key} 含无效执行者: {', '.join(bad)}，可选值: {', '.join(allowed)}")
        if len(set(order)) != len(order):
            raise ValueError(f"routing.json {key} 含重复执行者")
    if "weights" in data:
        weights = data["weights"]
        if not isinstance(weights, dict) or not weights:
            raise ValueError("routing.json weights 必须是非空对象")
        for name, value in weights.items():
            if name not in _workers():
                raise ValueError(f"routing.json weights 含无效执行者: {name}，可选值: {', '.join(_workers())}")
            if type(value) is not int or value < 1:
                raise ValueError(f"routing.json weights.{name} 必须是正整数")
    return data


def choose(prompt, settings, controller, cwd, parent=None, *, randomize=False, eligible=None):
    # Route on requested deliverables, excluding negative instructions.
    prompt = re.sub(r"(?:不要|禁止|无需|不得|do not |don't )[^。；，,;\n]*", "", prompt, flags=re.I)
    code = bool(re.search(r"代码|编程|重构|调试|修复|接口|函数|测试|实现|bug|fix|refactor|python|api|test|[.]py\b", prompt, re.I))
    docs = bool(re.search(r"报告|文档|表格|周报|说明书|markdown|readme|[.]md\b", prompt, re.I))
    hard = bool(re.search(r"跨文件|跨模块|架构|复杂|重构|并发|死锁|性能|refactor", prompt, re.I))
    git = any((p / ".git").exists() for p in (cwd, *cwd.parents))
    config = load_config(settings) or {}
    if randomize:
        choices = ["kiro", "codex", "claude"] if controller else ["kiro", "codex", "claude", "dsh", "workbuddy"]
        reason = "随机选择"
    elif controller:
        choices = ["kiro", "codex"]
        reason = "代码任务优先 Kiro" if hard or code else "综合任务优先 Kiro"
    elif docs and not code:
        choices, reason = ["workbuddy", "dsh", "codex"], "文档任务优先 WorkBuddy"
    elif hard or code:
        choices = ["kiro", "codex", "dsh"] if hard else ["kiro", "dsh", "codex"]
        reason = "编码优先 Kiro"
    else:
        choices, reason = ["dsh", "codex"], "常规执行优先 DSH"
    if not randomize:
        key = ("controller_order" if controller else "docs_order" if docs and not code
               else "code_order" if hard or code else "general_order")
        if key in config:
            choices = list(config[key])
            reason = f"按 routing.json {key} 顺序（{' > '.join(choices)}）"
    candidates, skipped = [], []
    for worker in choices:
        if worker == "codex" and (not git or (parent or {}).get("sandboxed")):
            continue
        if worker == "kiro" and not (settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
            continue
        from ..agents import get
        if get(worker).available(settings) is None:
            if eligible and not eligible(worker):
                continue
            if not controller and not randomize:
                why = unavailable(settings, worker, cwd)
                if why:
                    skipped.append(f"{worker}: {why}")
                    continue
            candidates.append(worker)
    note = f"；跳过 {'；'.join(skipped)}" if skipped else ""
    if candidates:
        if randomize:
            weights = config.get("weights")
            if not weights:
                chosen = secrets.choice(candidates)
                return chosen, f"随机选择 {chosen}（候选 {'、'.join(candidates)}）"
            pairs = [(w, weights.get(w, 1)) for w in candidates]
            pick = secrets.randbelow(sum(n for _, n in pairs))
            for chosen, n in pairs:
                if pick < n:
                    break
                pick -= n
            shown = "、".join(f"{w}={n}" for w, n in pairs)
            return chosen, f"按 routing.json weights 随机选择 {chosen}（可用候选权重 {shown}）"
        return candidates[0], reason + ("" if candidates[0] == choices[0] else f"，首选不可用，改用 {candidates[0]}") + note
    raise ValueError("未找到可用的自动路由目标，请检查 CLI、Git 目录和主控配置" + note)


def family(model, fallback):
    for name, pattern in (("openai", "gpt|codex|^o[134]"), ("anthropic", "claude|opus|sonnet|haiku"),
                          ("qwen", "qwen"), ("deepseek", "deepseek"), ("gemini", "gemini")):
        if re.search(pattern, model or "", re.I):
            return name
    return fallback


def reviewer(meta, settings, contributors=()):
    author = family(meta.get("model"), {"codex": "openai", "claude": "bailian"}.get(meta["worker"], "unknown"))
    families = {"claude": family(settings.review_model, "anthropic"),
                "codex": family(settings.codex_model, "openai")}
    # 双阶段模式下规划者也是作者：裁判不能是它，也不能和它同家族（禁止自审）
    planner = meta.get("planner")
    planned = {"codex": family(settings.codex_model, "openai"),
               "claude": family(settings.claude_model, "bailian")}.get(planner)
    wanted = meta.get("reviewer", "auto")
    if wanted != "auto" and wanted == planner:
        raise ValueError("裁判不能与规划者相同（禁止自审），请换一个裁判或规划者")
    options = [wanted] if wanted != "auto" else ["claude", "codex"]
    used = {m["worker"] for m in contributors}
    models = {family(m.get("model"), "unknown") for m in contributors}
    if wanted == "auto":
        options.sort(key=lambda name: name in used or families[name] in models)
    for name in options:
        if planner and (name in used or families[name] in models):
            continue
        if (name not in (meta["worker"], planner) and families[name] not in (author, planned)
                and available(getattr(settings, name + "_cmd"))):
            return name, f"{author} → {families[name]}"
    raise ValueError("没有可用的不同家族审查模型，请检查审查命令和模型设置")
