"""派发预览：按真实派发规则核对配置，给出实际生效的角色、执行流程、Codex 使用情况和限额。

复用 dispatch.prepare 的锁外步骤（别名、极致省额锁定、模板一致性、目录、规划者与裁判独立性），
不进入锁内阶段：不创建任务目录、不启动 Runner、不调用模型。随机路由只列候选，不当作已选定。
"""
from ..orchestration import budgets, dispatch, routing

NAMES = {"kiro": "Kiro", "codex": "Codex", "claude": "claude-bailian", "dsh": "DSH", "workbuddy": "WorkBuddy",
         "auto": "自动选择", "random": "随机选择", "none": "不启用"}
MODE_NAMES = {"standard": "标准模式", "economy": "节省模式", "saver": "极致省额"}
# 代表性的子任务描述：自动路由按任务内容分类，预览时把各类候选合在一起
SAMPLE_PROMPTS = ("实现函数并补测试", "跨文件重构架构", "编写文档和报告", "整理资料")
LIMIT_KEYS = ("max_children", "max_parallel", "max_autofix", "max_duration_s")


def _name(worker):
    return NAMES.get(worker, worker)


def _pool(settings, prompts, controller, cwd, randomize):
    """routing.choose 会逐个询问 eligible：记录询问过的可用执行者，得到候选集合，不做实际选择。"""
    seen = []

    def eligible(worker):
        if worker not in seen:
            seen.append(worker)
        return False

    for prompt in prompts:
        try:
            routing.choose(prompt, settings, controller, cwd, {}, randomize=randomize, eligible=eligible)
        except ValueError:
            pass
    return seen


def _mode(ctx):
    return "saver" if ctx.saver else "economy" if ctx.economy else "standard"


def preview(settings, args, kwargs, deps) -> dict:
    worker, prompt, cwd, timeout = args
    request = dispatch.DispatchRequest(worker, prompt if prompt.strip() else "预览", cwd, timeout, settings, **kwargs)
    ctx = dispatch.DispatchContext(**vars(request))
    try:
        dispatch.normalize(ctx)
    except Exception as exc:  # noqa: BLE001 - 预览把派发会报的错原样返回
        return {"ok": False, "error": str(exc)}
    requested = {"controller": ctx.worker, "worker": ctx.preferred_worker, "reviewer": ctx.reviewer, "planner": ctx.planner}
    error = None
    try:
        dispatch.freeze_acceptance(ctx, deps)
        dispatch.select_worker(ctx, deps)
        dispatch.precheck(ctx, deps)
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    try:
        workdir = dispatch.resolve_cwd(ctx.cwd, settings)
    except Exception:  # noqa: BLE001
        workdir = None
    out = {"ok": error is None, "error": error, "mode": _mode(ctx), "mode_name": MODE_NAMES[_mode(ctx)],
           "direct": not ctx.controller, "review_mode": settings.review_mode, "warnings": []}
    usage = {}  # 角色 -> must / may

    def uses(role, level):
        if level and (usage.get(role) != "must"):
            usage[role] = level

    roles = {}
    if not ctx.controller:
        pick = ctx.worker
        if requested["controller"] == "random" and workdir:
            pool = _pool(settings, [ctx.prompt], False, workdir, True)
            roles["worker"] = f"随机选择（候选 {'、'.join(map(_name, pool)) or '无'}）"
            if "codex" in pool:
                uses("执行者", "must" if pool == ["codex"] else "may")
        else:
            roles["worker"] = _name(pick)
            uses("执行者", "must" if pick == "codex" else None)
        out.update(roles=roles, steps=[f"{roles['worker']} 直接执行", "交付（不经主控验收和独立审查）"])
        out["codex"] = "must" if "must" in usage.values() else "may" if usage else "none"
        out["codex_roles"] = usage
        return out

    # 规划者
    planner = ctx.plan_worker if ctx.planner != "none" else None
    roles["planner"] = _name(planner) if planner else "不启用"
    if planner == "codex":
        uses("规划者", "must")
    # 主控
    if requested["controller"] == "random" and workdir:
        pool = _pool(settings, [ctx.prompt], True, workdir, True)
        roles["controller"] = f"随机选择（候选 {'、'.join(map(_name, pool)) or '无'}）"
        if "codex" in pool:
            uses("主控", "must" if pool == ["codex"] else "may")
    else:
        roles["controller"] = _name(ctx.worker) + ("（自动选择）" if requested["controller"] == "auto" else "")
        uses("主控", "must" if ctx.worker == "codex" else None)
    # 执行者（主控派发的子任务）
    preferred = ctx.preferred_worker
    if preferred in ("auto", "random"):
        pool = _pool(settings, SAMPLE_PROMPTS if preferred == "auto" else [ctx.prompt], False, workdir, preferred == "random") \
            if workdir else []
        label = "自动选择" if preferred == "auto" else "每个子任务随机选择"
        roles["worker"] = f"{label}（候选 {'、'.join(map(_name, pool)) or '无'}）"
        if "codex" in pool:
            uses("执行者", "may")
        worker_step = f"{label}执行者（候选 {'、'.join(map(_name, pool)) or '无'}）"
    else:
        roles["worker"] = _name(preferred)
        if preferred == "codex":
            uses("执行者", "may")  # 主控也可以不派发、自行完成
        worker_step = "Kiro Worker 并行执行" if preferred == "kiro" else f"{_name(preferred)} 执行子任务"
    # 裁判
    if settings.review_mode == "off":
        roles["reviewer"] = "独立审查已关闭"
        review_step = "独立审查已关闭（全局设置），不做终审"
        out["warnings"].append("全局独立审查已关闭：交付不经过独立终审。")
    elif ctx.reviewer != "auto":
        roles["reviewer"] = _name(ctx.reviewer)
        review_step = f"{_name(ctx.reviewer)} 独立终审"
        uses("裁判", "must" if ctx.reviewer == "codex" else None)
    else:
        expected = None
        try:
            expected = routing.reviewer({"worker": ctx.worker, "model": ctx.used_model or "", "reviewer": "auto",
                                         "planner": planner}, settings)[0]
        except (ValueError, KeyError, AttributeError):
            pass
        roles["reviewer"] = "自动选择" + (f"（预计 {_name(expected)}）" if expected else "")
        review_step = "自动选择裁判独立终审" + (f"（预计 {_name(expected)}）" if expected else "")
        if expected == "codex" or (routing.available(settings.codex_cmd) and preferred in ("auto", "random", "claude")):
            uses("裁判", "may")  # 子任务用了百炼时会改由 Codex 审查
    # 测试与限额
    tests, build = [], []
    if workdir:
        try:
            from ..execution import lifecycle
            policy = lifecycle.policy(settings.home, workdir)
            tests, build = policy.get("tests") or [], policy.get("build") or []
        except (OSError, ValueError) as exc:
            out["warnings"].append(f"项目配置无效：{exc}")
    if tests:
        test_step = f"自动集成测试（{len(tests)} 条测试命令{f'、{len(build)} 条构建命令' if build else ''}）与成果整合"
    else:
        test_step = "成果整合（项目未配置测试命令，由主控自行验证）"
    limits = {}
    if workdir:
        try:
            limits = budgets.effective(budgets.snapshot(settings.home, workdir), ctx.economy)
        except (OSError, ValueError) as exc:
            out["warnings"].append(f"预算配置无效，派发会被拒绝：{exc}")
    out["limits"] = {"budget": {k: limits[k] for k in LIMIT_KEYS if k in limits},
                     "per_worker": limits.get("max_per_worker", {}),
                     "economy_caps": dict(budgets.ECONOMY) if ctx.economy else {},
                     "max_running": settings.max_running, "max_kiro_running": settings.max_kiro_running}
    steps = ([f"{_name(planner)} 只读规划"] if planner else []) + [
        f"{roles['controller']} 主控", worker_step, test_step, review_step, "交付"]
    if ctx.economy and "codex" in (ctx.worker, preferred, planner):
        out["warnings"].append("节省模式下 Codex 使用低推理强度。")
    out.update(roles=roles, steps=steps, tests=len(tests), build=len(build), codex_roles=usage,
               codex="forbidden" if ctx.saver else "must" if "must" in usage.values() else "may" if usage else "none",
               effective={"worker": ctx.worker, "preferred_worker": preferred, "reviewer": ctx.reviewer,
                          "planner": ctx.planner, "economy": ctx.economy, "saver": ctx.saver})
    if ctx.saver and usage:  # 极致省额锁定后不应出现任何 Codex 路径
        out.update(ok=False, error="极致省额配置异常：仍存在 Codex 路径 " + "、".join(usage))
    return out
