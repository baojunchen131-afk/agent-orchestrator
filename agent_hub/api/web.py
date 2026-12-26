"""agent-hub 可视化平台：查看任务、派发、取消、修改配置和编排规则。

安全措施：
- 只监听本机回环地址。
- 所有 /api 请求必须带 Authorization: Bearer <token>。token 存在 <home>/web-token（权限 600），
  启动时打印带 token 的地址。token 放在 URL 的 # 片段里，不会发给服务器或写进访问日志。
- 校验 Host 头，防止 DNS rebinding。
- 不提供跨域（CORS）支持，其他网站的脚本无法带上 Authorization 头调用接口。
- 密钥只能写入或删除，接口不会返回密钥内容。
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import secrets
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..errors import describe, redact
from .. import agents, config, hub, main_tasks, models, main_detail, intervention, policy_api
from ..infrastructure.storage import atomic_write

STATIC = Path(__file__).resolve().parents[1] / "static"
MAX_BODY = 512 * 1024
MAX_STEERING = 200 * 1024


def token_file() -> Path:
    return config.home_dir() / "web-token"


def load_or_create_token(rotate: bool = False) -> str:
    path = token_file()
    if path.is_file() and not rotate:
        value = path.read_text().strip()
        if value:
            return value
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(32)
    config._atomic_write(path, value + "\n")
    return value


class Guard(BaseHTTPMiddleware):
    def __init__(self, app, token: str, allowed_hosts: set[str]):
        super().__init__(app)
        self.token = token
        self.allowed_hosts = allowed_hosts

    async def dispatch(self, request: Request, call_next):
        if request.headers.get("host", "") not in self.allowed_hosts:
            return JSONResponse({"error": "Host 不被允许"}, status_code=403)
        if request.url.path.startswith("/api/"):
            auth = request.headers.get("authorization", "")
            given = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
            if not given or not hmac.compare_digest(given, self.token):
                return JSONResponse({"error": "未授权，请使用启动时打印的地址打开页面"}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return response


def _err(msg, code: int = 400) -> JSONResponse:
    """错误响应：正文保持 {"error": ...} 并脱敏；HubError 的分类和可重试标识放在响应头。"""
    if not isinstance(msg, BaseException):
        return JSONResponse({"error": redact(msg)}, status_code=code)
    info = describe(msg)
    return JSONResponse({"error": info["error"]}, status_code=code,
                        headers={"X-Hub-Error-Kind": info["kind"], "X-Hub-Retryable": str(info["retryable"]).lower()})


async def _json(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY:
        raise hub.HubError("请求体过大")
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise hub.HubError("Content-Type 必须是 application/json")
    import json
    try:
        data = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise hub.HubError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise hub.HubError("请求体必须是 JSON 对象")
    return data


def handler(fn):
    """统一错误处理；每个请求都重新读取配置。"""
    async def wrapped(request: Request):
        try:
            return JSONResponse(await fn(request, config.load_settings()))
        except policy_api.ConflictError as exc:
            return _err(str(exc), 409)
        except hub.HubError as exc:
            return _err(exc)
        except ValueError as exc:  # ConfigError 是 ValueError 的子类
            return _err(str(exc))
    return wrapped


@handler
async def overview(request, settings):
    from .. import intervention
    try:  # 与待办页、主任务详情使用同一聚合结果计数
        open_cards = len(intervention.inbox(settings))
    except (OSError, ValueError, hub.HubError):
        open_cards = None
    return {"workers": hub.check_workers(settings), "stats": hub.stats(settings, days=7), "decisions_open": open_cards}


@handler
async def main_list(request, settings):
    qp = request.query_params

    def epoch(name):
        raw = qp.get(name, "")
        if raw == "":
            return None
        try:
            return int(raw) if raw.lstrip("-").isdigit() else float(raw)
        except ValueError:
            raise ValueError("筛选或分页参数无效") from None

    return await asyncio.to_thread(
        main_tasks.query, settings, q=qp.get("q", ""), project=qp.get("project", ""),
        scope=qp.get("scope", "active"), offset=int(qp.get("offset", 0)), limit=int(qp.get("limit", 30)),
        lead=qp.get("lead", ""), state=qp.get("state", ""), since=epoch("since"), until=epoch("until"))


@handler
async def main_overview(request, settings):
    return await asyncio.to_thread(main_detail.build, settings, request.path_params["main_id"])


@handler
async def main_events(request, settings):
    qp = request.query_params
    return await asyncio.to_thread(main_detail.page, settings, request.path_params["main_id"],
                                   qp.get("cursor", ""), int(qp.get("limit", 50)))


def _checkpoints():
    from .. import checkpoints  # 由恢复点模块提供 preview / restore
    return checkpoints


def _checkpoint_ids(request) -> tuple[str, str]:
    ids = request.path_params["main_id"], request.path_params["task_id"]
    for value in ids:
        if not value or len(value) > 200 or ".." in value or "/" in value or "\\" in value:
            raise hub.HubError("主任务或恢复点 ID 不合法")
    return ids


@handler
async def checkpoint_preview(request, settings):
    main_id, task_id = _checkpoint_ids(request)
    if await _json(request):
        raise hub.HubError("预览请求体必须是空对象")
    res = await asyncio.to_thread(_checkpoints().preview, settings, main_id, task_id)
    files = res.get("files") or []
    return {"token": str(res.get("token") or ""), "files": [str(f) for f in files],
            "total": int(res.get("total", len(files))), "stage": res.get("stage") or "",
            "branch": res.get("branch") or ""}


@handler
async def checkpoint_restore(request, settings):
    main_id, task_id = _checkpoint_ids(request)
    data = await _json(request)
    if data.get("confirm") is not True:
        raise hub.HubError("恢复必须显式确认（confirm: true）")
    token = data.get("token")
    if not isinstance(token, str) or not token.strip() or len(token) > 512:
        raise hub.HubError("缺少有效的预览 token，请先预览")
    res = await asyncio.to_thread(_checkpoints().restore, settings, main_id, task_id, token)
    path = res.get("path") if isinstance(res, dict) else res
    if not path:
        raise hub.HubError("恢复没有返回结果目录")
    return {"path": str(path)}


@handler
async def inbox(request, settings):
    return {"decisions": await asyncio.to_thread(intervention.inbox, settings)}


@handler
async def respond(request, settings):
    return await asyncio.to_thread(intervention.respond, settings, request.path_params["decision_id"],
                                   await _json(request))


@handler
async def main_archive(request, settings):
    data = await _json(request)
    return await asyncio.to_thread(main_tasks.set_archived, settings, request.path_params["main_id"],
                                   data.get("archived"))


@handler
async def task_list(request, settings):
    qp = request.query_params
    worker = qp.get("worker") or None
    status = qp.get("status") or None
    if worker and worker not in agents.names():
        raise hub.HubError("worker 参数不合法")
    if status and status not in hub.STATUSES + hub.lifecycle.DELIVERY_STATES:
        raise hub.HubError("status 参数不合法")
    limit = min(max(int(qp.get("limit", "100") or 100), 1), 500)
    return {"tasks": hub.list_tasks(settings, limit=limit, worker=worker, status=status, q=qp.get("q") or None)}


MODES = {"standard": (False, False), "economy": (True, False), "saver": (False, True)}


def _dispatch_args(data: dict) -> tuple[tuple, dict]:
    """/api/tasks 与派发预览共用的参数映射，保证预览和实际派发走同一套规则。

    mode（standard / economy / saver）是执行模式的显式写法，与 economy、saver 同时给出时必须一致；
    只给布尔值的旧客户端保持兼容（两者同时为 true 时按极致省额处理，与此前行为一致）。
    """
    timeout = data.get("timeout_s")
    timeout = int(timeout) if timeout not in (None, "") else None
    worker = str(data.get("worker", ""))
    if "controller" in data:
        controller = data["controller"]
        if controller not in ("kiro", "codex", "claude", "claude-bailian", "auto", "random"):
            raise hub.HubError("未知主控")
        worker = controller if controller in ("kiro", "auto", "random") else controller + "-lead"
    economy, saver = data.get("economy", False), data.get("saver", False)
    if "mode" in data:
        if data["mode"] not in MODES:
            raise hub.HubError("执行模式必须是 standard、economy 或 saver")
        economy, saver = MODES[data["mode"]]
        if any(key in data and data[key] != want for key, want in (("economy", economy), ("saver", saver))):
            raise hub.HubError("执行模式与 economy / saver 参数冲突：节省模式和极致省额不能同时开启")
    extra = {}
    if "timeout_retries" in data:
        extra["timeout_retries"] = data["timeout_retries"]
    if data.get("template"):
        extra["template"] = data["template"]
    acceptance = _acceptance(data.get("acceptance"))
    if acceptance:
        extra["acceptance"] = acceptance
    return (worker, str(data.get("prompt", "")), str(data.get("cwd", "")), timeout), dict(
        source="web", reviewer=data.get("reviewer", "auto"), economy=economy, saver=saver,
        preferred_worker=data.get("preferred_worker", "auto"), planner=data.get("planner") or "none", **extra)


@handler
async def task_create(request, settings):
    args, kwargs = _dispatch_args(await _json(request))
    return hub.delegate(*args[:4], settings, **kwargs)


def _task_id_or_none(value):
    from ..tasks.repository import TASK_ID_RE
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not TASK_ID_RE.fullmatch(value):
        raise hub.HubError("main_id 格式无效")
    return value


@handler
async def workspaces(request, settings):
    """Plan3 B3：千机管理工作区列表与盘点（只读）。"""
    from ..workspace import managed, registry
    if request.method == "POST":
        data = await _json(request)
        try:
            entry = await asyncio.to_thread(registry.create, settings, str(data.get("kind", "")), source=data.get("source") or None,
                                            method="clone" if data.get("source") else "dir", purpose=str(data.get("purpose", "")),
                                            main_id=_task_id_or_none(data.get("main_id")), name=str(data.get("name", "")))
        except registry.WorkspaceError as exc:
            raise hub.HubError(str(exc)) from exc
        return {"workspace": entry}
    root = managed.root(settings)
    return {"root": str(root) if root else None, "kinds": managed.KIND_NAMES,
            "workspaces": await asyncio.to_thread(registry.listing, settings),
            "legacy": await asyncio.to_thread(registry.legacy_archives, settings)}


@handler
async def workspace_action(request, settings):
    """归档、删除原目录、恢复、保留分别是独立操作；删除需要单独确认。"""
    from ..workspace import registry
    wid, action = request.path_params["wid"], request.path_params["action"]
    data = await _json(request)
    ops = {"preview": lambda: registry.preview(settings, wid),
           "archive": lambda: registry.archive(settings, wid, confirm_state=data.get("confirm_state")),
           "remove": lambda: registry.remove_original(settings, wid, confirmed=data.get("confirmed") is True),
           "restore": lambda: registry.restore(settings, wid),
           "keep": lambda: registry.keep(settings, wid, data.get("keep", True) is not False)}
    if action not in ops:
        raise hub.HubError("未知操作")
    try:
        return {"workspace": await asyncio.to_thread(ops[action])}
    except registry.WorkspaceError as exc:
        raise hub.HubError(str(exc)) from exc


@handler
async def main_accept(request, settings):
    """C5：人工确认交付（追加记录，不改测试与审查结论）；GET 返回历史记录。"""
    from .. import main_detail
    from ..quality import manual_acceptance
    main = request.path_params["main_id"]
    if request.method == "GET":
        return {"history": manual_acceptance.history(settings, main)}
    data = await _json(request)
    row = await asyncio.to_thread(main_detail.find, settings, main)
    entry = await asyncio.to_thread(manual_acceptance.confirm, settings, row, note=data.get("note"), evidence=data.get("evidence"),
                                    skipped=data.get("skipped") or [], request_id=data.get("request_id"))
    return {"entry": entry}


@handler
async def main_archive_batch(request, settings):
    """C5：批量归档 / 恢复主任务（只改展示状态，不删除执行记录）。逐个处理，返回每项结果。"""
    data = await _json(request)
    ids, archived = data.get("main_ids"), data.get("archived")
    if not isinstance(ids, list) or not ids or len(ids) > 200 or not all(isinstance(i, str) for i in ids):
        raise hub.HubError("main_ids 必须是 1 到 200 个主任务编号")
    out = []
    for main in dict.fromkeys(ids):
        try:
            out.append(await asyncio.to_thread(main_tasks.set_archived, settings, main, archived))
        except ValueError as exc:
            out.append({"main_id": main, "error": str(exc)})
    return {"results": out}


@handler
async def respond_group(request, settings):
    """A4：同一主任务的一组事项一次提交。"""
    from .. import intervention
    data = await _json(request)
    return {"items": await asyncio.to_thread(intervention.respond_many, settings, request.path_params["main_id"],
                                             data.get("answers"), data.get("request_id"))}


@handler
async def preview_dispatch(request, settings):
    """按派发规则核对配置并给出实际执行流程，不创建任务、不调用模型。"""
    from . import dispatch_preview as preview
    data = await _json(request)
    try:
        args, kwargs = _dispatch_args(data)
    except (hub.HubError, ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}
    return await asyncio.to_thread(preview.preview, settings, args, kwargs, hub._dispatch_deps())


MAX_ACCEPTANCE = 50
MAX_ACCEPTANCE_TEXT = 500


def _acceptance(value) -> list[str]:
    """逐行验收清单：去掉空行，校验类型与长度。"""
    if value in (None, ""):
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise hub.HubError("acceptance 必须是字符串数组")
    items = [x.strip() for x in value if x.strip()]
    if len(items) > MAX_ACCEPTANCE:
        raise hub.HubError(f"验收项最多 {MAX_ACCEPTANCE} 条")
    if any(len(x) > MAX_ACCEPTANCE_TEXT for x in items):
        raise hub.HubError(f"单条验收项最多 {MAX_ACCEPTANCE_TEXT} 字")
    return items


@handler
async def task_continue(request, settings):
    data = await _json(request)
    timeout = data.get("timeout_s")
    extra = {}
    if data.get("acceptance") is not None:  # 只有修改清单时前端才传
        reason = data.get("acceptance_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise hub.HubError("修改验收清单必须填写原因")
        if len(reason) > MAX_ACCEPTANCE_TEXT:
            raise hub.HubError(f"修改原因最多 {MAX_ACCEPTANCE_TEXT} 字")
        extra = {"acceptance": _acceptance(data["acceptance"]), "acceptance_reason": reason.strip()}
    return hub.continue_task(request.path_params["task_id"], str(data.get("prompt", "")),
                             int(timeout) if timeout not in (None, "") else None, settings, **extra)


@handler
async def schedule_priority(request, settings):
    data = await _json(request)
    priority = data.get("priority")
    if not isinstance(priority, int) or isinstance(priority, bool) or abs(priority) > 1_000_000:
        raise hub.HubError("priority 必须是 -1000000 到 1000000 之间的整数")
    node_id = request.path_params["node_id"]
    return await asyncio.to_thread(main_detail.prioritize, settings, request.path_params["main_id"], node_id, priority)


@handler
async def workdirs_get(request, settings):
    worker = request.query_params.get("worker") or "kiro"
    if worker in ("claude-lead", "claude-bailian-lead", "claude-bailian"):
        worker = "claude"
    if worker in ("auto", "random", "direct", "codex-lead", "kiro-worker", "auto-worker", "random-worker"):
        worker = "codex"
    if worker not in agents.names():
        raise hub.HubError("worker 参数不合法")
    return {"dirs": hub.list_workdirs(settings, worker)}


@handler
async def workdir_check(request, settings):
    from pathlib import Path as _P
    p = _P(request.query_params.get("path", "")).expanduser()
    return {"exists": p.is_absolute() and p.is_dir()}


# ===== 追加需求相关 API =====

@handler
async def manual_control(request, settings):
    from .. import manual
    return await asyncio.to_thread(manual.action, settings, request.path_params["main_id"], await _json(request))


@handler
async def change_create(request, settings):
    """创建追加需求变更。"""
    from .. import changes
    data = await _json(request)
    requirement_text = str(data.get("requirement_text", "")).strip()
    reason = str(data.get("reason", "")).strip()

    if not requirement_text:
        raise hub.HubError("追加需求内容不能为空")
    if not reason:
        raise hub.HubError("变更原因不能为空")

    return await asyncio.to_thread(
        changes.append_requirement,
        request.path_params["main_id"],
        requirement_text,
        reason,
        settings
    )


@handler
async def change_confirm(request, settings):
    """确认追加需求变更。"""
    from .. import changes
    return await asyncio.to_thread(
        changes.confirm_change,
        request.path_params["main_id"],
        request.path_params["change_id"],
        settings
    )


@handler
async def change_retry(request, settings):
    from .. import changes
    body = await _json(request)
    return await asyncio.to_thread(changes.deliver, settings, request.path_params["main_id"],
                                   body.get("owner"), retry_id=request.path_params["change_id"])


@handler
async def change_reject(request, settings):
    """拒绝追加需求变更。"""
    from .. import changes
    return await asyncio.to_thread(
        changes.reject_change,
        request.path_params["main_id"],
        request.path_params["change_id"],
        settings
    )


@handler
async def change_pending(request, settings):
    """获取当前待确认的变更。"""
    from .. import changes
    pending = await asyncio.to_thread(
        changes.get_pending_change,
        request.path_params["main_id"],
        settings
    )
    return {"pending": pending}


@handler
async def change_list(request, settings):
    """列出主任务的所有变更历史。"""
    from .. import changes
    changes_list = await asyncio.to_thread(
        changes.list_changes,
        request.path_params["main_id"],
        settings
    )
    return {"changes": changes_list}


@handler
async def task_detail(request, settings):
    return hub.detail(request.path_params["task_id"], settings)


@handler
async def task_plan_refresh(request, settings):
    return await asyncio.to_thread(hub.repair_plan, request.path_params["task_id"], settings)


@handler
async def task_log(request, settings):
    qp = request.query_params
    return hub.read_log(request.path_params["task_id"], qp.get("stream", "stdout"),
                        int(qp.get("offset", "0") or 0), settings)


async def task_cancel(request: Request):
    from starlette.concurrency import run_in_threadpool
    try:
        settings = config.load_settings()
        return JSONResponse(await run_in_threadpool(hub.cancel, request.path_params["task_id"], settings))
    except hub.HubError as exc:
        return _err(exc)
    except config.ConfigError as exc:
        return _err(str(exc))


@handler
async def config_get(request, settings):
    return {
        "fields": config.effective_config(),
        "secrets": config.secret_status(),
        "files": {"config": str(config.config_file()), "env": str(config.env_file()),
                  "steering": str(config.steering_file())},
    }


@handler
async def config_put(request, settings):
    data = await _json(request)
    config.save_config(data)
    return await config_get.__wrapped_impl__(request, config.load_settings())


@handler
async def secret_put(request, settings):
    data = await _json(request)
    config.set_secret(request.path_params["key"], str(data.get("value", "")))
    return {"secrets": config.secret_status()}


@handler
async def secret_delete(request, settings):
    config.set_secret(request.path_params["key"], None)
    return {"secrets": config.secret_status()}


@handler
async def steering_get(request, settings):
    path = config.steering_file()
    return {"path": str(path), "content": path.read_text(encoding="utf-8") if path.is_file() else ""}


@handler
async def steering_put(request, settings):
    data = await _json(request)
    content = data.get("content")
    if not isinstance(content, str):
        raise hub.HubError("content 必须是字符串")
    if len(content.encode("utf-8")) > MAX_STEERING:
        raise hub.HubError("内容过大")
    path = config.steering_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, content)
    return {"path": str(path), "saved": True}


async def _config_view(request, settings):
    return {
        "fields": config.effective_config(),
        "secrets": config.secret_status(),
        "files": {"config": str(config.config_file()), "env": str(config.env_file()),
                  "steering": str(config.steering_file())},
    }


config_get.__wrapped_impl__ = _config_view  # config_put 保存后复用同一份视图


@handler
async def policy_get(request, settings):
    return await asyncio.to_thread(policy_api.get, settings, request.path_params["kind"])


@handler
async def policy_put(request, settings):
    data = await _json(request)
    return await asyncio.to_thread(policy_api.put, settings, request.path_params["kind"], data)


@handler
async def models_get(request, settings):
    from starlette.concurrency import run_in_threadpool
    refresh = request.query_params.get("refresh") == "1"
    return await run_in_threadpool(models.available_models, settings, refresh)


@handler
async def templates_get(request, settings):
    """获取模板列表。"""
    from ..template_stats import load_templates
    return {"templates": await asyncio.to_thread(load_templates, settings.home)}


@handler
async def template_update(request, settings):
    """更新指定模板。"""
    from ..template_stats import update_template
    data = await _json(request)
    template_id = request.path_params["template_id"]
    templates = await asyncio.to_thread(update_template, settings.home, template_id, data)
    return {"templates": templates}


@handler
async def preferences_get(request, settings):
    """获取偏好设置和决策记忆。"""
    from ..preferences import preferences_get as _get
    return await asyncio.to_thread(_get, settings)


@handler
async def preferences_record(request, settings):
    """记录业务决策。"""
    from ..preferences import preferences_record as _record
    data = await _json(request)
    return await asyncio.to_thread(_record, settings, data)


@handler
async def preferences_revoke(request, settings):
    """撤销决策记录。"""
    from ..preferences import preferences_revoke as _revoke
    decision_id = request.path_params["decision_id"]
    return await asyncio.to_thread(_revoke, settings, decision_id)


async def index(request):
    return FileResponse(STATIC / "index.html")


def create_app(token: str, port: int) -> Starlette:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    routes = [
        Route("/", index),
        Route("/api/overview", overview),
        Route("/api/main-tasks", main_list, methods=["GET"]),
        Route("/api/main-tasks/{main_id}", main_overview, methods=["GET"]),
        Route("/api/main-tasks/{main_id}/events", main_events, methods=["GET"]),
        Route("/api/decisions", inbox, methods=["GET"]),
        Route("/api/decisions/{decision_id}/responses", respond, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/responses", respond_group, methods=["POST"]),
        Route("/api/main-tasks/archive", main_archive_batch, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/archive", main_archive, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/acceptance", main_accept, methods=["GET", "POST"]),
        Route("/api/main-tasks/{main_id}/checkpoints/{task_id}/preview", checkpoint_preview, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/checkpoints/{task_id}/restore", checkpoint_restore, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/schedule/{node_id}/priority", schedule_priority, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/manual", manual_control, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/changes", change_create, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/changes", change_list, methods=["GET"]),
        Route("/api/main-tasks/{main_id}/changes/pending", change_pending, methods=["GET"]),
        Route("/api/main-tasks/{main_id}/changes/{change_id}/confirm", change_confirm, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/changes/{change_id}/retry", change_retry, methods=["POST"]),
        Route("/api/main-tasks/{main_id}/changes/{change_id}/reject", change_reject, methods=["POST"]),
        Route("/api/tasks", task_list, methods=["GET"]),
        Route("/api/tasks", task_create, methods=["POST"]),
        Route("/api/tasks/{task_id}", task_detail),
        Route("/api/tasks/{task_id}/log", task_log),
        Route("/api/tasks/{task_id}/plan/refresh", task_plan_refresh, methods=["POST"]),
        Route("/api/tasks/{task_id}/cancel", task_cancel, methods=["POST"]),
        Route("/api/tasks/{task_id}/continue", task_continue, methods=["POST"]),
        Route("/api/config", config_get, methods=["GET"]),
        Route("/api/config", config_put, methods=["PUT"]),
        Route("/api/models", models_get),
        Route("/api/dispatch/preview", preview_dispatch, methods=["POST"]),
        Route("/api/workspaces", workspaces, methods=["GET", "POST"]),
        Route("/api/workspaces/{wid}/{action}", workspace_action, methods=["POST"]),
        Route("/api/templates", templates_get, methods=["GET"]),
        Route("/api/templates/{template_id}", template_update, methods=["PUT"]),
        Route("/api/preferences", preferences_get, methods=["GET"]),
        Route("/api/preferences", preferences_record, methods=["POST"]),
        Route("/api/preferences/{decision_id}", preferences_revoke, methods=["DELETE"]),
        Route("/api/workdirs", workdirs_get),
        Route("/api/workdirs/check", workdir_check),
        Route("/api/secrets/{key}", secret_put, methods=["PUT"]),
        Route("/api/secrets/{key}", secret_delete, methods=["DELETE"]),
        Route("/api/steering", steering_get, methods=["GET"]),
        Route("/api/steering", steering_put, methods=["PUT"]),
        Route("/api/policies/{kind}", policy_get, methods=["GET"]),
        Route("/api/policies/{kind}", policy_put, methods=["PUT"]),
        Mount("/static", StaticFiles(directory=STATIC)),
    ]
    return Starlette(routes=routes, middleware=[Middleware(Guard, token=token, allowed_hosts=hosts)])


def main() -> None:
    parser = argparse.ArgumentParser(description="agent-hub 可视化平台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--rotate-token", action="store_true", help="重新生成访问 token")
    args = parser.parse_args()
    token = load_or_create_token(rotate=args.rotate_token)
    try:  # 给旧任务补上会话 id；失败不影响启动
        filled = hub.backfill_sessions(config.load_settings())
        if any(filled.values()):
            print(f"agent-hub web: 已补齐旧任务的会话 id：{filled}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"agent-hub web: 补齐会话 id 失败：{exc}", flush=True)
    print(f"agent-hub web: http://127.0.0.1:{args.port}/#token={token}", flush=True)
    uvicorn.run(create_app(token, args.port), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
