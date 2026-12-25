"""agent-hub MCP server：把 Codex、dsh 和 WorkBuddy 暴露成主控 agent（Kiro）可以调用的工具。

Kiro 子任务使用独立执行者配置，不能递归派发。

任务是异步的：delegate_task 立即返回 task_id，之后用 wait_task / get_task 取结果。
这样长任务不会卡住 MCP 调用，也能并行派发多个任务。
"""
from __future__ import annotations

import json
import os

from mcp.server.mcpserver import MCPServer

from .. import hub, models
from ..errors import describe, redact
from ..config import ConfigError, load_settings

mcp = MCPServer("agent-hub")


def _dump(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _check_task(task_id, settings):
    # 当前有效主控：自己派发的子任务，以及续跑时从中断轮次接管的子任务
    owner = os.environ.get(hub.PARENT_ENV)
    if owner:
        hub.check_owner(task_id, owner, settings)


PATROL_HINT = "Hub 自动巡检提示，仅供判断；不要仅因日志安静就取消或重复派发子任务"


def _with_alerts(data, settings):
    """主控查询子任务时附上 Hub 巡检发现的异常和里程碑（不额外调用模型）。"""
    owner = os.environ.get(hub.PARENT_ENV)
    if owner and isinstance(data, dict) and "error" not in data:
        alerts = hub.patrol_alerts(owner, settings)
        if alerts:
            data = {**data, "patrol_alerts": alerts, "patrol_hint": PATROL_HINT}
    return data


def _safe(fn, *args, **kwargs) -> str:
    # 每次调用都重新读取配置，网页上的修改立即生效
    try:
        settings = load_settings()
        if fn in (hub.get, hub.cancel):
            _check_task(args[0], settings)
        result = fn(*args, settings=settings, **kwargs)
        return _dump(_with_alerts(result, settings) if fn is hub.get else result)
    except hub.HubError as exc:  # 返回格式保持 {"error": ...}，只脱敏
        return _dump({"error": describe(exc)["error"]})
    except ConfigError as exc:
        return _dump({"error": redact(str(exc))})


@mcp.tool()
def delegate_task(
    worker: str, prompt: str, cwd: str, timeout_s: int | None = None,
    model: str | None = None, isolate: bool = False, optional: bool = False, retry_of: str | None = None,
    depends_on: list[str] | None = None,
) -> str:
    """把一个任务派发给 worker agent，在后台执行，立即返回 task_id。

    worker 选择：
    - kiro-worker：Kiro 订阅执行者，优先用于编码。random 从可用执行者随机选。
    - auto：Hub 依据任务文字、可用工具和主控环境选择 Worker。
    - dsh：DeepSeek Harness，适合边界清晰的编码、改代码、跑测试、批量任务。
    - claude：claude-bailian 执行者，可读写文件，不能运行 shell。
    - codex：本机 Codex CLI，适合复杂编码、重构和测试。
    - workbuddy：腾讯 WorkBuddy，适合文档、报告、数据整理、办公类任务。
    - 其他：经 AGENT_HUB_AGENTS 注册的 Worker，按名字指定；未注册的名字会被拒绝。

    worker 看不到主控的对话上下文，prompt 必须自包含：目标、相关文件路径、约束、验收标准。

    Args:
        worker: "auto"、"random"、"kiro-worker"、"claude"、"codex"、"dsh" 或 "workbuddy"
        prompt: 完整的任务描述
        cwd: worker 的工作目录（绝对路径），必须在允许的根目录之内
        optional: 仅用于可选子任务，失败不阻断交付。默认子任务必须成功。
        depends_on: 显式依赖，填写当前主控已成功的子任务 ID。重试时自动继承。
        retry_of: 重试失败的子任务时传原任务 ID，继承原任务是否必需，成功后解除阻断。
        isolate: 同仓并行写入时设为 true，cwd 传主控仓库根目录。Hub 返回独立 cwd 和 branch，提示词使用相对路径。
        timeout_s: 超时秒数，默认 1800
        model: 可选。本任务使用的模型，必须是 list_models 返回的可选值之一；不传则用配置页的默认模型。
            dsh 的格式是 provider/model（如 bailian/deepseek-v4.1-flash），workbuddy 只写模型 ID。Codex 可直接指定本机可用的模型 ID。
    """
    return _safe(hub.delegate, worker, prompt, cwd, timeout_s, source="mcp", model=model, isolate=isolate, optional=optional,
                 retry_of=retry_of, depends_on=depends_on)


@mcp.tool()
def decision_exchange(questions: list[dict] | None = None, ack_batch: str = "") -> str:
    """仅运行中的主控使用。questions 提交一组 hub_issue 对象。留空查询，ready 后传 ack_batch 确认收到。
    确认后可以提交下一批新问题。相同请求只处理一次。ask 和 reject 未授权执行，L3 只允许明确授权范围内的操作。
    """
    from ..live_decisions import exchange
    return _safe(exchange, questions=questions, ack_batch=ack_batch)


@mcp.tool()
async def schedule_tasks(tasks: list[dict] | None = None, wait_s: int = 30) -> str:
    """仅运行中的主控使用。批量提交 DAG 子任务，Hub 按依赖、优先级（整数，大者先）和提交顺序派发并补位。

    tasks 每项：id（批内唯一）、prompt（自包含）、worker（默认 auto）、depends_on（批内 id 列表）、
    priority（默认 0）、isolate（同仓并行写入设 true）。cwd 固定为主控项目目录。
    整批先校验（缺失依赖、成环都会拒绝），失败节点阻塞下游，无关节点继续。
    本次最多等 wait_s 秒（上限 50）。返回 done=false 时必须继续空参调用 schedule_tasks() 直到 done=true，
    重复提交同一批按续调处理。不要再用 delegate_task 重复派发这些节点。
    """
    from .. import scheduler
    try:
        return _dump(await scheduler.schedule(load_settings(), tasks=tasks, wait_s=wait_s))
    except hub.HubError as exc:  # 返回格式保持 {"error": ...}，只脱敏
        return _dump({"error": describe(exc)["error"]})
    except ConfigError as exc:
        return _dump({"error": redact(str(exc))})


@mcp.tool()
def create_workspace(kind: str, source: str = "", purpose: str = "", name: str = "") -> str:
    """在千机工作根目录下新建独立工作区并登记，返回实际路径。

    kind：development（开发副本）、review（审查副本）、acceptance（验收项目）、temp（临时文件）。
    source 是 Git 仓库路径时做独立克隆，否则新建空目录。不要在正式 workspace 下自建副本。
    """
    from ..workspace import registry
    try:
        settings = load_settings()
        owner = os.environ.get(hub.PARENT_ENV) or None
        main = hub._safe_meta(hub.task_path(owner, settings)).get("agent_root") or owner if owner else None
        entry = registry.create(settings, kind, source=source or None, method="clone" if source else "dir",
                                purpose=purpose, main_id=main, task_id=owner, name=name)
        return _dump({k: entry[k] for k in ("id", "path", "kind", "method", "source", "main_id", "commit")})
    except (registry.WorkspaceError, hub.HubError, ConfigError) as exc:
        return _dump({"error": redact(str(exc))})


@mcp.tool()
def release_worktree(task_id: str) -> str:
    """主控合并后释放已成功子任务的干净工作树，保留分支。"""
    return _safe(hub.release_worktree, task_id)


@mcp.tool()
def list_models() -> str:
    """列出 Codex、dsh 和 workbuddy 可选的模型，以及各自的默认模型（不调用模型）。

    派发前用它确认 delegate_task 的 model 参数能填哪些值。
    """
    def run(settings):
        data = models.available_models(settings)
        return {w: {"default": getattr(settings, f) or data[w].get("default") or "账号或 profile 默认",
                    "choices": data[w].get("choices", []), "error": data[w].get("error")}
                for w, f in (("claude", "claude_model"), ("codex", "codex_model"), ("dsh", "dsh_model"), ("workbuddy", "wb_model"))}
    return _safe(run)


@mcp.tool()
async def wait_task(task_id: str, wait_s: int = 45) -> str:
    """等待任务结束，最多等 wait_s 秒（上限 50）。结束则返回结果，否则返回当前进度。

    任务仍是 running 时可以再次调用继续等待。自动换人时请使用返回的新 task_id。

    Args:
        task_id: delegate_task 返回的 task_id
        wait_s: 本次最多等待的秒数
    """
    try:
        settings = load_settings()
        _check_task(task_id, settings)
        from ..worker_fallback import replacement
        result = await hub.wait(task_id, wait_s, settings)
        try:
            new_id = replacement(task_id, result, settings)
        except hub.HubError as exc:
            result["fallback_error"] = str(exc)
        else:
            if new_id:
                result = dict(hub.get(new_id, settings), retry_of=task_id,
                              fallback_reason="原执行程序无启动权限，已切换 Worker，请使用新 task_id")
        return _dump(_with_alerts(result, settings))
    except hub.HubError as exc:  # 返回格式保持 {"error": ...}，只脱敏
        return _dump({"error": describe(exc)["error"]})
    except ConfigError as exc:
        return _dump({"error": redact(str(exc))})


@mcp.tool()
def get_task(task_id: str) -> str:
    """立即返回任务状态；已结束的任务返回 worker 的最终输出。

    status 取值：running / succeeded / failed / timeout / cancelled / lost

    Args:
        task_id: delegate_task 返回的 task_id
    """
    return _safe(hub.get, task_id)


@mcp.tool()
def cancel_task(task_id: str) -> str:
    """取消一个正在运行的任务（终止 worker 进程组）。

    Args:
        task_id: 要取消的 task_id
    """
    return _safe(hub.cancel, task_id)


@mcp.tool()
def list_tasks(limit: int = 20) -> str:
    """列出最近的任务及其状态。

    Args:
        limit: 最多返回多少条
    """
    return _safe(hub.list_tasks, limit=limit)


@mcp.tool()
def check_workers() -> str:
    """检查 Codex、dsh 和 WorkBuddy（以及 Kiro 主控）是否可用（可执行文件、API key、允许的目录），不调用模型。"""
    return _safe(hub.check_workers)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
