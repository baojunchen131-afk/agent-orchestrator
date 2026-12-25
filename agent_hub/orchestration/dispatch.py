"""派发的锁外阶段：参数规范化、验收清单冻结、执行者选择、目录与模型预检、规划模式判定。

由 hub.delegate 依次调用，逻辑从原 delegate 逐字迁移，校验顺序和错误文案保持不变。
锁内的并发、预算、归属和工作区检查见 orchestration/launch.py。
需要读取任务记录的地方经 deps 调用 hub 传入的函数，测试对 hub._status 等的替换仍然生效。
本模块不导入 agent_hub.hub、runner、server、web。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

from .. import acceptance as accept, agents, models, routing, stages
from ..config import Settings, protected_dirs, validate
from ..agents import AgentUnavailable
from ..errors import HubError, InvalidRequest, ModelUnavailable  # noqa: F401  HubError 供调用方捕获
from ..tasks.repository import TASK_ID_RE

PARENT_ENV = "AGENT_HUB_PARENT_TASK"
ALIASES = {"claude-bailian": "claude", "claude-bailian-lead": "claude-lead"}


@dataclass
class DispatchRequest:
    """hub.delegate 的入参，字段和默认值与原签名一致。"""
    worker: str
    prompt: str
    cwd: str
    timeout_s: int | None
    settings: Settings
    source: str = 'mcp'
    model: str | None = None
    review_of: str | None = None
    continue_info: dict | None = None
    isolate: bool = False
    reviewer: str = 'auto'
    economy: bool = False
    saver: bool = False
    template: str | None = None
    preferred_worker: str = 'auto'
    optional: bool = False
    retry_of: str | None = None
    planner: str = 'none'
    planned: dict | None = None
    stage: dict | None = None
    depends_on: list[str] | None = None
    timeout_retries: int = 2
    acceptance: list[str] | None = None
    review_digest: str | None = None
    schedule_key: str | None = None


@dataclass
class DispatchContext(DispatchRequest):
    """锁外阶段逐步填充的结果，锁内阶段从这里取值。"""
    requested: object = None
    controller: object = None
    frozen: object = None
    execution_name: object = None
    reason: object = None
    owner: object = None
    owner_meta: object = None
    workdir: object = None
    timeout: object = None
    is_kiro: object = None
    used_model: object = None
    run_dir: object = None
    argv: object = None
    stdin_text: object = None
    git_base: object = None
    parent_id: object = None
    plan_worker: object = None

    adopts: object = None
    agent_file: object = None
    cfg: object = None
    chain_budget: object = None
    git_root: object = None
    held: object = None
    meta: object = None
    parent: object = None
    prior_dir: object = None
    project: object = None
    protect_bailian: object = None
    recovery_scope: object = None
    retry_spec: object = None
    returning: object = None
    sandboxed: object = None
    snap: object = None
    takeover_hint: object = None
    task_dir: object = None
    task_id: object = None
    work_prompt: object = None


def deps_of(*, task_path, status, safe_meta, check_owner) -> SimpleNamespace:
    """调用方注入的任务记录读取函数。"""
    return SimpleNamespace(task_path=task_path, status=status, safe_meta=safe_meta, check_owner=check_owner)


def resolve_cwd(cwd: str, settings: Settings) -> Path:
    path = Path(cwd).expanduser().resolve()
    if not path.is_dir():
        raise InvalidRequest(f"工作目录不存在: {path}")
    from ..workspace import managed
    kind = managed.kind_of(settings, path)
    if kind == "archive":
        raise InvalidRequest(f"工作目录 {path} 位于千机历史归档目录，归档只读，不能作为写入目标")
    if kind and path in managed.writable_roots(settings):
        raise InvalidRequest(f"不能把 {path} 整个用途目录作为工作目录，请使用其中的具体工作区")
    if kind and managed.registered_state(settings, path) in ("archived", "removed"):
        raise InvalidRequest(f"工作区 {path} 已归档，恢复后才能派发")
    if not any(path == root or path.is_relative_to(root) for root in (*settings.allowed_roots, *managed.writable_roots(settings))):
        roots = ", ".join(str(r) for r in settings.allowed_roots)
        extra = f"；千机管理目录：{managed.root(settings)} 下的 {'、'.join(managed.WRITABLE_KINDS)}" if managed.root(settings) else ""
        raise InvalidRequest(f"工作目录 {path} 不在允许的范围内（允许: {roots}{extra}）")
    return path


def check_not_protected(path: Path, settings: Settings, worker: str = "") -> None:
    """工作目录不能是受保护目录或在其内部；默认也不能是 Kiro 运行目录本身、不能是受保护目录的上级。

    配置页打开“允许把 Kiro 运行目录作为目标项目目录”后，Kiro 任务可以用 Kiro 运行目录（以及受保护目录的上级）
    作为目标：受保护目录仍写进 Kiro 的权限配置。Codex / dsh / WorkBuddy 没有可配置的禁止写入列表，始终不放开。
    """
    loose = settings.allow_workspace_target and worker == "kiro"
    if path == settings.kiro_workspace and not loose:
        raise InvalidRequest(f"不能把 Kiro 运行目录 {path} 作为工作目录（其中包含 agent-hub 和 .kiro 配置），请选择具体的项目目录；"
                       "如需放开，在配置页打开“允许把 Kiro 运行目录作为目标项目目录”（只对 Kiro 主控任务生效）")
    for p in protected_dirs(settings):
        if path == p or path.is_relative_to(p):
            raise InvalidRequest(f"工作目录 {path} 位于受保护目录 {p} 内，agent 不能修改它（可在配置页“受保护目录”调整）")
        if p.is_relative_to(path) and not loose:
            raise InvalidRequest(f"工作目录 {path} 包含受保护目录 {p}，worker 在里面可写（可在配置页“受保护目录”调整）")


def resolve_model(worker: str, model: str | None, settings: Settings) -> tuple[Settings, str]:
    """按任务指定 Codex / dsh / workbuddy 的模型。返回 (本任务使用的 settings, 实际模型名；空表示默认)。

    指定的模型必须在 models.available_models 返回的可选列表里；列表读取失败时只校验格式。
    """
    from ..config import EDITABLE
    field = agents.get(worker).model_field or None if worker in agents.names() else None
    model = (model or "").strip()
    if not model:
        return settings, (getattr(settings, field, "") if field else "") or ""
    if not field:
        raise ModelUnavailable("只有 claude-bailian、Codex、dsh 和 workbuddy 支持按任务指定模型")
    if field not in EDITABLE:  # 外部 Worker 的模型字段不在 Hub 配置中，无法校验和替换
        raise ModelUnavailable(f"{worker} 不支持按任务指定模型")
    info = {} if worker in ("codex", "claude") else models.available_models(settings).get(worker, {})
    if info.get("choices") and model not in info["choices"]:
        raise ModelUnavailable(f"{worker} 不支持模型 {model}，可选值: {', '.join(info['choices'])}（不传 model 则用默认）")
    try:
        validate({field: model})
    except ValueError as exc:
        raise ModelUnavailable(str(exc)) from exc
    return replace(settings, **{field: model}), model


def _choose_planner(planner: str, reviewer: str, settings: Settings) -> str:
    """规划者必须可用；自动选择优先 Codex，避开指定的裁判（禁止自审）。"""
    names = {"codex": "Codex CLI 命令", "claude": "claude-bailian 命令"}
    options = list(stages.PLANNERS) if planner == "auto" else [planner]
    for name in options:
        if planner == "auto" and name == reviewer:
            continue
        if routing.available(getattr(settings, name + "_cmd")):
            return name
    if planner == "auto":
        raise AgentUnavailable("没有可用的规划者：Codex 和 claude-bailian 都不可用或与裁判相同，请检查配置页命令或改为不规划")
    raise AgentUnavailable(f"规划者 {planner} 不可用，请检查配置页的“{names[planner]}”，或改为不规划")



def _inherited_acceptance(continue_info: dict, settings: Settings, deps) -> dict | None:
    """续跑、接管、返工继承上一轮清单；只有用户修订（版本递增）才能改变，不能自动降低。"""
    try:
        prior = deps.safe_meta(deps.task_path(continue_info["task_id"], settings)).get("acceptance")
    except HubError:
        prior = None
    if "acceptance" not in continue_info:
        return prior
    new = continue_info["acceptance"]
    if new is not None and not accept.valid(new):
        raise InvalidRequest("验收清单格式无效")
    if prior and not continue_info.get("acceptance_changed") and new != prior:
        raise InvalidRequest("验收清单只能由用户显式修订，不能自动降低")
    if prior and continue_info.get("acceptance_changed") and (not new or new["version"] <= prior["version"]
                                                            or not new["reason"].strip()):
        raise InvalidRequest("修订验收清单必须写明理由并递增版本")
    return new


def _check_template(ctx: DispatchContext) -> None:
    """模板只预填配置：新派发时提交的角色和执行模式必须与模板一致，否则按自定义派发，统计不归入模板。"""
    from ..template_stats import dispatch_fields, load_templates
    templates = load_templates(ctx.settings.home)
    if ctx.source != "web" or not isinstance(ctx.template, str) or ctx.template not in templates:
        raise InvalidRequest("无效的任务模板")
    if ctx.stage or ctx.continue_info:
        return  # 规划阶段的内部派发与续跑沿用原任务的模板
    want = dispatch_fields(templates[ctx.template])
    got = {"worker": ctx.worker, "preferred_worker": ctx.preferred_worker, "reviewer": ctx.reviewer,
           "planner": ctx.planner, "economy": ctx.economy, "saver": ctx.saver}
    diff = [k for k in want if got[k] != want[k]]
    if diff:
        raise InvalidRequest(f"提交的配置与模板「{templates[ctx.template]['name']}」不一致（{'、'.join(diff)}），"
                             "请恢复模板配置或改为自定义")


def normalize(ctx: DispatchContext) -> None:
    """别名、类型和取值校验，极致省额锁定，执行模式后缀，规划与验收清单的入口限制。"""
    if not all(isinstance(x, str) for x in (ctx.worker, ctx.reviewer, ctx.preferred_worker, ctx.planner)):
        raise InvalidRequest("角色必须是字符串")
    ctx.worker, ctx.reviewer, ctx.preferred_worker, ctx.planner = (ALIASES.get(x, x) for x in (ctx.worker, ctx.reviewer, ctx.preferred_worker, ctx.planner))
    if ctx.preferred_worker not in ("auto", "random", *agents.names()):
        raise InvalidRequest("无效的执行者")
    if ctx.reviewer not in ("auto", "claude", "codex") or not isinstance(ctx.economy, bool) or not isinstance(ctx.saver, bool):
        raise InvalidRequest("审查员或成本模式不合法")
    if ctx.planner not in stages.PLANNER_CHOICES:
        raise InvalidRequest("规划者只能是 none、auto、codex 或 claude-bailian（只读规划）")
    if (ctx.planned and ctx.source != "plan") or (ctx.source == "plan" and not ctx.planned) or (ctx.stage and (
            ctx.source != "web" or ctx.worker not in stages.PLANNERS or ctx.planner != "none")):
        raise InvalidRequest("规划阶段参数只供 Hub 内部使用")
    if ctx.template is not None:
        _check_template(ctx)
    if type(ctx.timeout_retries) is not int or not 0 <= ctx.timeout_retries <= 2:
        raise InvalidRequest("超时恢复次数必须是 0、1 或 2")
    ctx.requested = ctx.worker
    if ctx.source == "mcp" and ctx.worker == "kiro":
        raise InvalidRequest("未知 worker: kiro，执行模式请用 kiro-worker")
    ctx.controller = ctx.source in ("web", "autofix", "plan") and ctx.worker in ("kiro", "codex-lead", "claude-lead", "auto", "random")
    # 极致省额模式：锁定 Kiro 主控执行、百炼终审，禁用隐式 Codex
    if ctx.saver:
        if ctx.source not in ("web", "autofix"):
            raise InvalidRequest("极致省额模式仅支持网页或 API 派发")
        if not ctx.controller:
            raise InvalidRequest("极致省额模式需要主控任务")
        if ctx.settings.review_mode == "off":
            raise InvalidRequest("请先开启独立审查再使用极致省额模式")
        ctx.worker = "kiro"
        ctx.model = None
        ctx.preferred_worker = "kiro"
        ctx.reviewer = "claude"
        ctx.planner = "none"
        ctx.economy = False
    if ctx.worker in ("kiro-worker", "random-worker", "auto-worker"):
        ctx.worker = ctx.worker.removesuffix("-worker")
    if ctx.planner != "none" and (not ctx.controller or ctx.source != "web" or ctx.continue_info):
        raise InvalidRequest("规划者只用于网页或 API 新派发的主控任务")
    if ctx.acceptance is not None and (not ctx.controller or ctx.source != "web" or ctx.continue_info):
        raise InvalidRequest("验收清单只能在网页或 API 新派发主控时提供，续跑请用 continue_task 显式修订")


def freeze_acceptance(ctx: DispatchContext, deps) -> None:
    """冻结用户清单；续跑继承上一轮，监工和规划者沿用规划阶段的清单。"""
    try:
        ctx.frozen = accept.freeze(ctx.acceptance)  # 规划前冻结用户清单
    except accept.AcceptanceError as exc:
        raise InvalidRequest(str(exc)) from exc
    if ctx.continue_info:
        ctx.frozen = _inherited_acceptance(ctx.continue_info, ctx.settings, deps)
    elif ctx.planned:
        ctx.frozen = ctx.planned.get("acceptance")
        if ctx.frozen is not None and not accept.valid(ctx.frozen):
            raise InvalidRequest("执行计划合并后的验收清单无效")
    elif ctx.stage:
        ctx.frozen = ctx.stage.get("acceptance")


def route_eligible(ctx: DispatchContext, candidate: str) -> bool:
    """自动 / 随机路由的候选是否可用：主控不能与指定裁判相同，且必须还有不同家族的裁判（禁止自审）。

    select_worker 与派发预览共用这条规则。
    """
    if ctx.settings.review_mode == "off":
        return True
    if ctx.controller:
        if candidate == ctx.reviewer:
            return False
        if ctx.planner == "none" and ctx.reviewer == "auto":
            return True
        try:
            chosen = _choose_planner(ctx.planner, ctx.reviewer, ctx.settings) if ctx.planner != "none" else None
            participants = []
            if chosen and ctx.preferred_worker not in ("auto", "random"):
                participants.append({"worker": ctx.preferred_worker, "model": getattr(ctx.settings, ctx.preferred_worker + "_model", "")})
            routing.reviewer({"worker": candidate, "model": getattr(ctx.settings, candidate + "_model", ""),
                              "planner": chosen, "reviewer": ctx.reviewer}, ctx.settings, participants)
        except (ValueError, HubError):
            return False
    elif ctx.owner_meta.get("planner"):
        try:
            routing.reviewer(ctx.owner_meta, ctx.settings, [{"worker": candidate, "model": getattr(ctx.settings, candidate + "_model", "")}])
        except ValueError:
            return False
    return True


def select_worker(ctx: DispatchContext, deps) -> None:
    """继承主控指定的执行者，按 auto / random 路由，去掉 -lead 后缀。"""
    ctx.execution_name = "kiro-worker" if ctx.preferred_worker == "kiro" else ctx.preferred_worker
    ctx.reason = "手动选择"
    ctx.owner = os.environ.get(PARENT_ENV, "") if ctx.source == "mcp" else ""
    ctx.owner_meta = deps.safe_meta(deps.task_path(ctx.owner, ctx.settings)) if ctx.owner and TASK_ID_RE.match(ctx.owner) else {}
    if ctx.owner_meta:
        ctx.saver = ctx.owner_meta.get("saver", False)
        ctx.economy = ctx.owner_meta.get("economy", False)
        selected = ctx.owner_meta.get("preferred_worker", "auto")
        if selected != "auto" and ctx.worker in ("auto", "random", *agents.names()):
            if ctx.worker != selected:
                ctx.model = None
            ctx.worker, ctx.reason = selected, "主控任务指定执行者"
    if ctx.worker in ("auto", "random"):
        denied_worker = None
        if ctx.retry_of and ctx.owner_meta:
            prior_worker = deps.check_owner(ctx.retry_of, ctx.owner, ctx.settings)
            if deps.status(deps.task_path(ctx.retry_of, ctx.settings)).get("launch_permission_denied"):
                denied_worker = prior_worker["worker"]

        def eligible(candidate):
            return candidate != denied_worker and route_eligible(ctx, candidate)
        try:
            ctx.worker, ctx.reason = routing.choose(ctx.prompt, ctx.settings, ctx.controller, resolve_cwd(ctx.cwd, ctx.settings), ctx.owner_meta,
                                            randomize=ctx.worker == "random", eligible=eligible)
        except ValueError as exc:  # 没有可用的路由目标
            raise AgentUnavailable(str(exc)) from exc
    elif ctx.controller and ctx.worker.endswith("-lead"):
        ctx.worker = ctx.worker.removesuffix("-lead")
    if ctx.planned and ctx.planned.get("route_reason"):
        ctx.reason = ctx.planned["route_reason"]  # 自动选择的监工在规划前已确定，保留当时的理由


def precheck(ctx: DispatchContext, deps) -> None:
    """目录、超时、Kiro 配置、模型、审查员、依赖、optional 与 schedule_key 校验。"""
    if ctx.economy and ctx.worker == "codex":
        ctx.settings = replace(ctx.settings, codex_effort="low")
    allowed = agents.names()  # 执行者与主控取值相同，见 agents 注册表
    if ctx.source == "review" and (not ctx.review_of or ctx.worker not in ("claude", "codex")):
        raise InvalidRequest("裁判必须关联原任务")
    if ctx.review_of and ctx.source != "review" or ctx.review_digest and not ctx.review_of:
        raise InvalidRequest("只允许独立审查流程指定原任务")
    if ctx.worker not in allowed:
        raise InvalidRequest(f"未知 worker: {ctx.worker}，可选值: {', '.join(allowed)}")
    if not ctx.prompt.strip():
        raise InvalidRequest("prompt 不能为空")
    ctx.workdir = resolve_cwd(ctx.cwd, ctx.settings)
    check_not_protected(ctx.workdir, ctx.settings, ctx.worker)
    if ctx.worker in ("codex", "claude") and not ctx.review_of and any(ctx.workdir.is_relative_to(r) or r.is_relative_to(ctx.workdir)
                                                   for r in ctx.settings.read_only_roots):
        raise InvalidRequest("工作目录与只读目录重叠")
    if ctx.owner_meta.get("worker") in ("codex", "claude") and not ctx.workdir.is_relative_to(Path(ctx.owner_meta["cwd"])):
        raise InvalidRequest("子任务必须位于主控项目内")
    default_timeout = min(ctx.settings.review_timeout_s, ctx.settings.max_timeout_s) if ctx.review_of else ctx.settings.default_timeout_s
    ctx.timeout = default_timeout if ctx.timeout_s is None else ctx.timeout_s
    if not 1 <= ctx.timeout <= ctx.settings.max_timeout_s:
        raise InvalidRequest(f"timeout_s 必须在 1 到 {ctx.settings.max_timeout_s} 之间")
    ctx.is_kiro = ctx.worker == "kiro"
    ctx.used_model = ctx.settings.kiro_model if ctx.is_kiro else ""
    if ctx.is_kiro and ctx.model:
        raise ModelUnavailable("Kiro 的模型在配置页设置，不支持按任务指定")
    if ctx.is_kiro:
        # Kiro 必须在 workspace 根目录运行才能加载 .kiro；用户选的项目目录写进 prompt
        if not (ctx.settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
            raise InvalidRequest(f"缺少主控 agent 配置: {ctx.settings.kiro_workspace}/.kiro/agents/orchestrator.json")
        ctx.run_dir = ctx.settings.kiro_workspace
        if any(ctx.workdir == ro or ctx.workdir.is_relative_to(ro) for ro in ctx.settings.read_only_roots):
            raise InvalidRequest(f"目标项目目录 {ctx.workdir} 在只读参考目录内，Kiro 不能修改它")
        ctx.argv = ctx.stdin_text = None  # 需要 task_id 生成专用 agent，在锁内拼装
        # 结束后用来生成审查用的 diff；继续任务沿用原任务的基线，审查覆盖所有轮次的改动
        ctx.git_base = (ctx.continue_info or {}).get("git_base")
    else:
        ctx.git_base = (ctx.continue_info or {}).get("git_base")
        ctx.run_dir = ctx.workdir
        ctx.settings, ctx.used_model = resolve_model(ctx.worker, ctx.model, ctx.settings)
        if ctx.worker == "claude" and ctx.review_of:
            ctx.used_model = ctx.settings.review_model
    ctx.parent_id = os.environ.get(PARENT_ENV, "") if ctx.source == "mcp" else ""
    if ctx.parent_id and not TASK_ID_RE.match(ctx.parent_id):
        ctx.parent_id = ""

    if ctx.controller and ctx.preferred_worker == "kiro" and not (ctx.settings.kiro_workspace / ".kiro/agents/orchestrator.json").is_file():
        raise InvalidRequest("指定的 Kiro 执行者缺少 agent 配置")
    if ctx.controller and ctx.preferred_worker not in ("auto", "random") and agents.get(ctx.preferred_worker).available(
            ctx.settings):
        raise AgentUnavailable("指定执行者的命令不可用，请检查配置")
    ctx.plan_worker = ctx.planner if ctx.planner != "none" else ((ctx.planned or {}).get("worker") or (ctx.continue_info or {}).get("planner"))
    if ctx.planner != "none":
        ctx.plan_worker = ctx.planner = _choose_planner(ctx.planner, ctx.reviewer, ctx.settings)
    if ctx.controller and (ctx.plan_worker or ctx.reviewer != "auto") and ctx.settings.review_mode != "off":
        try:
            contributors = []
            if ctx.plan_worker and ctx.preferred_worker not in ("auto", "random"):
                contributors.append({"worker": ctx.preferred_worker, "model": getattr(ctx.settings, ctx.preferred_worker + "_model", "")})
            routing.reviewer({"worker": ctx.worker, "model": ctx.used_model, "reviewer": ctx.reviewer,
                              "planner": ctx.plan_worker}, ctx.settings, contributors)
        except ValueError as exc:  # 没有可用的不同家族裁判，或裁判与规划者冲突
            raise AgentUnavailable(str(exc)) from exc
    if ctx.depends_on and (not ctx.parent_id or ctx.retry_of or not isinstance(ctx.depends_on, list)
                       or not all(isinstance(d, str) for d in ctx.depends_on)):
        raise InvalidRequest("只有新子任务可以指定依赖，重试自动继承")
    if not isinstance(ctx.optional, bool) or ((ctx.optional or ctx.retry_of) and not ctx.parent_id):
        raise InvalidRequest("只有子任务可设置 optional 或 retry_of")
    if ctx.schedule_key is not None and not isinstance(ctx.schedule_key, str):
        raise InvalidRequest("schedule_key 必须是字符串")
    ctx.schedule_key = (ctx.schedule_key or "").strip() or None
    if ctx.schedule_key and (ctx.source != "mcp" or not ctx.parent_id or ctx.review_of):
        raise InvalidRequest("schedule_key 只能用于主控通过 MCP 派发的子任务")
    if ctx.schedule_key and (len(ctx.schedule_key) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in ctx.schedule_key)):
        raise InvalidRequest("schedule_key 不能超过 200 字或包含控制字符")


def planner_request(ctx: DispatchContext) -> dict | None:
    """双阶段模式返回派发规划者的参数（由 hub.delegate 递归派发），否则返回 None。"""
    if ctx.planner != "none":
        # 双阶段：先派只读规划者，监工参数记在规划任务里，规划成功后由 Hub 启动监工
        lead_name = ctx.worker if ctx.worker == "kiro" else ctx.worker + "-lead"
        return _planner_call(
            ctx.planner, ctx.prompt, str(ctx.workdir), ctx.timeout, ctx.settings, source="web", reviewer=ctx.reviewer,
            economy=ctx.economy, saver=ctx.saver, template=ctx.template, preferred_worker=ctx.preferred_worker,
            stage={"worker": lead_name, "preferred_worker": ctx.preferred_worker, "reviewer": ctx.reviewer,
                   **({"timeout_retries": ctx.timeout_retries} if ctx.timeout_retries != 2 else {}),
                   "economy": ctx.economy, "timeout_s": ctx.timeout, "route_reason": ctx.reason,
                   **({"acceptance": ctx.frozen} if ctx.frozen else {})})
    return None


def _planner_call(worker, prompt, cwd, timeout_s, settings, **kwargs) -> dict:
    return {"worker": worker, "prompt": prompt, "cwd": cwd, "timeout_s": timeout_s, "settings": settings, **kwargs}


def prepare(request: DispatchRequest, deps) -> DispatchContext:
    """按原顺序执行锁外步骤。"""
    ctx = DispatchContext(**vars(request))
    normalize(ctx)
    freeze_acceptance(ctx, deps)
    select_worker(ctx, deps)
    precheck(ctx, deps)
    return ctx
