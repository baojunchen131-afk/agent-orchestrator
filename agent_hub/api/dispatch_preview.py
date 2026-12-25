"""派发预览：按真实派发规则核对配置，给出实际生效的角色、执行流程、Codex 使用情况和限额。

复用 dispatch.prepare 的锁外步骤（别名、极致省额锁定、模板一致性、目录、规划者与裁判独立性），
不进入锁内阶段：不创建任务目录、不启动 Runner、不调用模型。随机路由只列候选，不当作已选定。
"""
from ..orchestration import budgets, dispatch, routing
from ..execution import sandbox
from ..quality import review

NAMES = {"kiro": "Kiro", "codex": "Codex", "claude": "claude-bailian", "dsh": "DSH", "workbuddy": "WorkBuddy",
         "auto": "自动选择", "random": "随机选择", "none": "不启用"}
MODE_NAMES = {"standard": "标准模式", "economy": "节省模式", "saver": "极致省额"}
# 代表性的子任务描述：自动路由按任务内容分类，预览时把各类候选合在一起
SAMPLE_PROMPTS = ("实现函数并补测试", "跨文件重构架构", "编写文档和报告", "整理资料")
LIMIT_KEYS = ("max_children", "max_parallel", "max_autofix", "max_duration_s")


def _name(worker):
    return NAMES.get(worker, worker)


def _pool(settings, prompts, controller, cwd, randomize, parent=None):
    """routing.choose 会逐个询问 eligible：记录询问过的可用执行者，得到候选集合，不做实际选择。"""
    seen = []

    def eligible(worker):
        if worker not in seen:
            seen.append(worker)
        return False

    for prompt in prompts:
        try:
            routing.choose(prompt, settings, controller, cwd, parent or {}, randomize=randomize, eligible=eligible)
        except ValueError:
            pass
    return seen


def _mode(ctx):
    return "saver" if ctx.saver else "economy" if ctx.economy else "standard"


LEAD_NAMES = {"kiro": "kiro", "codex": "codex-lead", "claude": "claude-lead"}


def preview(settings, args, kwargs, deps) -> dict:
    """预览入口。随机主控不做真实抽选：枚举合法的主控候选，逐个按真实规则计算后稳定汇总（C6）。"""
    if args[0] == "random" and not kwargs.get("saver"):
        return _random_lead(settings, args, kwargs, deps)
    return _preview(settings, args, kwargs, deps)


def _random_lead(settings, args, kwargs, deps) -> dict:
    worker, prompt, cwd, timeout = args
    ctx = dispatch.DispatchContext(**vars(dispatch.DispatchRequest(worker, prompt if prompt.strip() else "预览", cwd, timeout,
                                                                   settings, **kwargs)))
    try:
        dispatch.normalize(ctx)
        workdir = dispatch.resolve_cwd(ctx.cwd, settings)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if not ctx.controller:
        return _preview(settings, args, kwargs, deps)
    pool = [w for w in _pool(settings, [ctx.prompt], True, workdir, True) if dispatch.route_eligible(ctx, w)]
    if not pool:
        return {"ok": False, "error": "没有可用的随机主控候选，请检查 CLI、Git 目录和主控配置"}
    views = [_preview(settings, (LEAD_NAMES[w], prompt, cwd, timeout), kwargs, deps) for w in sorted(pool)]
    out = dict(views[0])
    out["roles"] = dict(out.get("roles") or {}, controller=f"随机选择（候选 {'、'.join(_name(w) for w in sorted(pool))}）")
    if out.get("steps"):
        out["steps"] = [s if not s.endswith(" 主控") else f"随机选择的主控（{'、'.join(_name(w) for w in sorted(pool))}）"
                        for s in out["steps"]]
    detail = {}
    for v in views:  # 每个候选里都必定使用才算必定，否则只要有候选会用就是可能
        for d in v.get("codex_detail") or []:
            detail.setdefault(d["role"], []).append(d)
    merged = []
    for role, items in detail.items():
        level = "must" if len(items) == len(views) and all(i["level"] == "must" for i in items) else "may"
        reason = items[0]["reason"] if level == "must" else "随机选择的部分主控候选下：" + items[0]["reason"]
        merged.append({"role": role, "level": level, "reason": reason})
    levels = [m["level"] for m in merged]
    out.update(codex_detail=merged, codex_roles={m["role"]: m["level"] for m in merged},
               codex="must" if "must" in levels else "may" if levels else "none",
               ok=any(v.get("ok") for v in views), error=None if any(v.get("ok") for v in views) else views[0].get("error"),
               effective=dict(out.get("effective") or {}, worker="random"), candidates=sorted(pool))
    return out


def _preview(settings, args, kwargs, deps) -> dict:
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
    usage = {}  # 角色 -> {"level": must / may, "reason": 触发条件}

    def uses(role, level, reason):
        if level and (usage.get(role, {}).get("level") != "must"):
            usage[role] = {"level": level, "reason": reason}

    def candidates(pool):
        return f"候选 {'、'.join(map(_name, pool)) or '无'}"

    roles = {}
    if not ctx.controller:
        if requested["controller"] == "random" and workdir:
            pool = _pool(settings, [ctx.prompt], False, workdir, True)
            roles["worker"] = f"随机选择（{candidates(pool)}）"
            if "codex" in pool:
                uses("执行者", "must" if pool == ["codex"] else "may", "随机选择的候选包含 Codex")
            step = f"随机选择执行者直接执行（{candidates(pool)}）"
        else:
            roles["worker"] = _name(ctx.worker)
            if ctx.worker == "codex":
                uses("执行者", "must", "直接派发给 Codex 执行")
            step = f"{_name(ctx.worker)} 直接执行"
        out.update(roles=roles, steps=[step, "交付（不经主控验收和独立审查）"])
        return _finish(out, ctx, usage)

    # 规划者
    planner = ctx.plan_worker if ctx.planner != "none" else None
    roles["planner"] = f"{_name(planner)}（只读规划）" if planner else "不启用独立规划"
    if planner == "codex":
        uses("规划者", "must", "先由 Codex 只读规划")
    # 主控
    if requested["controller"] == "random" and workdir:
        pool = _pool(settings, [ctx.prompt], True, workdir, True)
        # 与 dispatch.select_worker 共用候选规则：不能与裁判相同，且要留有不同家族的裁判
        pool = [w for w in pool if dispatch.route_eligible(ctx, w)]
        roles["controller"] = f"随机选择（{candidates(pool)}）"
        if "codex" in pool:
            uses("主控", "must" if pool == ["codex"] else "may", "随机选择主控的候选包含 Codex")
    else:
        roles["controller"] = _name(ctx.worker) + ("（自动选择）" if requested["controller"] == "auto" else "")
        if ctx.worker == "codex":
            uses("主控", "must", "Codex 担任主控")
    # 执行者：主控按需派发，可能不派发、只派一个，或受预算与并发限制串行
    limits, per_worker = {}, {}
    if workdir:
        try:
            snapshot = budgets.effective(budgets.snapshot(settings.home, workdir), ctx.economy)
            limits = {k: snapshot[k] for k in LIMIT_KEYS if k in snapshot}
            per_worker = snapshot.get("max_per_worker", {})
        except (OSError, ValueError) as exc:
            out["warnings"].append(f"预算配置无效，派发会被拒绝：{exc}")
    parallel = min(settings.max_running, limits.get("max_parallel", settings.max_running))
    serial = parallel <= 1 or limits.get("max_children") == 1
    preferred = ctx.preferred_worker
    # 与 launch 一致：Kiro 和百炼主控在启用系统沙箱时以沙箱运行，routing.choose 不会给沙箱主控的子任务选 Codex
    lead_sandboxed = bool((ctx.is_kiro or ctx.worker == "claude") and settings.kiro_sandbox and sandbox.available())
    if preferred in ("auto", "random"):
        pool = (_pool(settings, SAMPLE_PROMPTS if preferred == "auto" else [ctx.prompt], False, workdir,
                      preferred == "random", {"sandboxed": lead_sandboxed}) if workdir else [])
        if preferred == "auto":
            roles["worker"] = f"自动选择（{candidates(pool)}）"
            worker_step = "按任务内容和可用性自动选择执行者"
        else:
            roles["worker"] = f"每个子任务随机选择（{candidates(pool)}）"
            worker_step = "每个子任务随机选择执行者"
        if "codex" in pool:
            uses("执行者", "may", f"{'自动' if preferred == 'auto' else '随机'}选择的候选包含 Codex，主控按需派发")
    else:
        roles["worker"] = f"{_name(preferred)}（按需派发）"
        worker_step = f"{_name(preferred)} 按需执行"
        if preferred == "codex":
            uses("执行者", "may", "主控按需派发给 Codex，也可能自行完成")
    worker_step += "，串行执行" if serial else "，支持并行"
    # 裁判：终审在任务结束后按实际改动决定，派发前只能确定一部分跳过条件
    review_skip = review.skip_reason(settings.review_mode, review.in_repo(workdir) if workdir else None)
    if review_skip:
        roles["reviewer"] = f"不做终审（{review_skip}）"
        review_step = f"不做独立终审（{review_skip}）"
        if settings.review_mode == "off":
            out["warnings"].append("全局独立审查已关闭：交付不经过独立终审。")
    else:
        if ctx.reviewer != "auto":
            name = _name(ctx.reviewer)
        else:
            expected = None
            try:
                expected = routing.reviewer({"worker": ctx.worker, "model": ctx.used_model or "", "reviewer": "auto",
                                             "planner": planner}, settings)[0]
            except (ValueError, KeyError, AttributeError):
                pass
            name = "自动选择" + (f"，预计 {_name(expected)}" if expected else "")
        roles["reviewer"] = f"{name}（满足条件时终审）"
        review_step = f"{name} 独立终审（{review.REVIEW_CONDITION}）"
        if ctx.reviewer == "codex":
            uses("裁判", "may", review.REVIEW_CONDITION)
        elif ctx.reviewer == "auto" and _codex_can_review(ctx, planner, settings):
            uses("裁判", "may", "自动裁判按实际参与者的模型家族选择，且" + review.REVIEW_CONDITION)
    # 测试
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
    if workdir:  # A3：与重新派发共用的权限预检（只读）
        from ..execution import preflight
        from ..infrastructure.config import protected_dirs
        out["preflight"] = preflight.check(settings, workdir, [], bool(ctx.is_kiro),
                                           protected=protected_dirs(settings))
    out["limits"] = {"budget": limits, "per_worker": per_worker,
                     "economy_caps": dict(budgets.ECONOMY) if ctx.economy else {},
                     "max_running": settings.max_running, "max_kiro_running": settings.max_kiro_running,
                     "task_parallel": parallel, "serial": serial}
    steps = ([f"{_name(planner)} 只读规划"] if planner else []) + [
        f"{roles['controller']} 主控", worker_step, test_step, review_step, "交付"]
    if ctx.economy and usage:
        out["warnings"].append("节省模式下 Codex 使用低推理强度。")
    out.update(roles=roles, steps=steps, tests=len(tests), build=len(build),
               effective={"worker": ctx.worker, "preferred_worker": preferred, "reviewer": ctx.reviewer,
                          "planner": ctx.planner, "economy": ctx.economy, "saver": ctx.saver})
    return _finish(out, ctx, usage)


def _codex_can_review(ctx, planner, settings) -> bool:
    """按 routing.reviewer 的家族规则判断 Codex 能否担任裁判（与主控或规划者同家族时永远不会选它）。"""
    try:
        routing.reviewer({"worker": ctx.worker, "model": ctx.used_model or "", "reviewer": "codex", "planner": planner}, settings)
        return True
    except (ValueError, KeyError, AttributeError):
        return False


def _finish(out, ctx, usage):
    """汇总 Codex 使用：极致省额为禁止；任一角色明确使用为 must；否则有可能使用的角色为 may；都没有为 none。"""
    levels = [u["level"] for u in usage.values()]
    out["codex"] = "forbidden" if ctx.saver else "must" if "must" in levels else "may" if levels else "none"
    out["codex_roles"] = {role: u["level"] for role, u in usage.items()}
    out["codex_detail"] = [{"role": role, **u} for role, u in usage.items()]
    if ctx.saver and usage:  # 极致省额锁定后不应出现任何 Codex 路径
        out.update(ok=False, error="极致省额配置异常：仍存在 Codex 路径 " + "、".join(usage))
    return out
