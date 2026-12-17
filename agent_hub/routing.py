"""Local routing decisions. No model calls or inferred prices."""
import re
import shutil


def lead(meta):
    return meta.get("worker") == "kiro" or meta.get("role") == "lead"


def available(cmd):
    return bool(cmd and shutil.which(cmd[0]))


def choose(prompt, settings, controller, cwd, parent=None):
    # Route on requested deliverables, excluding negative instructions.
    prompt = re.sub(r"(?:不要|禁止|无需|不得|do not |don't )[^。；，,;\n]*", "", prompt, flags=re.I)
    code = bool(re.search(r"代码|编程|重构|调试|修复|接口|函数|测试|实现|bug|fix|refactor|python|api|test|[.]py\b", prompt, re.I))
    docs = bool(re.search(r"报告|文档|表格|周报|说明书|markdown|readme|[.]md\b", prompt, re.I))
    hard = bool(re.search(r"跨文件|跨模块|架构|复杂|重构|并发|死锁|性能|refactor", prompt, re.I))
    git = any((p / ".git").exists() for p in (cwd, *cwd.parents))
    if controller:
        choices = ["codex", "kiro"] if (hard or code) else ["kiro", "codex"]
        reason = "代码任务优先 Codex" if choices[0] == "codex" else "综合任务优先 Kiro"
    elif docs and not code:
        choices, reason = ["workbuddy", "dsh", "codex"], "文档任务优先 WorkBuddy"
    elif hard and (parent or {}).get("worker") != "codex":
        choices, reason = ["codex", "dsh"], "复杂编码优先 Codex"
    else:
        choices, reason = ["dsh", "codex"], "常规执行优先 DSH"
    for worker in choices:
        if worker == "codex" and (not git or (parent or {}).get("sandboxed")):
            continue
        if worker == "kiro" and not (settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
            continue
        if available(getattr(settings, ("wb" if worker == "workbuddy" else worker) + "_cmd")):
            return worker, reason + ("" if worker == choices[0] else f"，首选不可用，改用 {worker}")
    raise ValueError("未找到可用的自动路由目标，请检查 CLI、Git 目录和主控配置")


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
