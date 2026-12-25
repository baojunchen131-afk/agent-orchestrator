"""配置层。每次调用 load_settings() 都重新读取，因此网页上的修改立即生效。

优先级（后者覆盖前者）：
  内置默认值 → 进程环境变量（AGENT_HUB_*）→ <home>/config.json（网页修改的就是这个文件）

密钥（DEEPSEEK_API_KEY、BAILIAN_API_KEY）单独放在 env 文件（默认项目根目录的 .env.local，权限 600，已加入 .gitignore）。
它只在启动 worker 时注入 worker 的环境，不写进 config.json、任务记录或日志。
进程环境中已有同名变量时，以进程环境为准。
"""
from __future__ import annotations

import json
import re
import os
import shlex
from ..codex import default_command
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from ..infrastructure.storage import atomic_write

DSH_APP_BIN = "/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
KIRO_BIN = str(Path.home() / ".local/bin/kiro-cli")
WB_APP_CLI = "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"
# agent-hub 自己的项目目录。Kiro 和 worker 不能修改它，否则可以改掉限制自己的代码
HUB_ROOT = Path(__file__).resolve().parents[2]
# 本仓库的上一级目录（workspace 根目录）
DEFAULT_ROOT = Path(__file__).resolve().parents[3]
# target：只能写派发时选的目标项目目录；allowed：可以写所有“允许的工作目录”
WRITE_SCOPES = ("target", "allowed")
# off：不审查；changed：Kiro 任务成功且目标目录（git 仓库）有改动时，自动启动独立审查
REVIEW_MODES = ("changed", "off")
CHOICES = {"codex_effort": ("", "low", "medium", "high", "xhigh"), "wb_permission_mode": None, "kiro_write_scope": WRITE_SCOPES, "review_mode": REVIEW_MODES}
PERMISSION_MODES = ("acceptEdits", "default", "plan", "dontAsk", "auto", "bypassPermissions")
# 从 env 文件注入 worker 环境的变量。CODEBUDDY_INTERNET_ENVIRONMENT 不是密钥，
# 但 WorkBuddy 用 API key 认证时必须和 key 一起设置（国内版为 internal），所以放在一起。
SECRET_KEYS = ("DEEPSEEK_API_KEY", "BAILIAN_API_KEY", "CODEBUDDY_API_KEY", "CODEBUDDY_INTERNET_ENVIRONMENT")

# 网页可以修改的字段：名称 → (类型, 说明)
EDITABLE = {
    "allowed_roots": ("paths", "worker 允许的工作目录"),
    "kiro_workspace": ("dir", "Kiro 运行目录（需包含 .kiro/agents/orchestrator.json）"),
    "kiro_write_scope": ("choice", "Kiro 可写范围"),
    "read_only_roots": ("paths?", "只读参考目录"),
    "agentpilot_root": ("dir?", "千机工作根目录（开发、审查、验收副本、临时文件与归档；留空不启用）"),
    "protected_roots": ("paths?", "受保护目录"),
    "allow_workspace_target": ("bool", "允许把 Kiro 运行目录作为目标项目目录"),
    "kiro_sandbox": ("bool", "用系统沙箱限制 Kiro 的写入"),
    "kiro_cmd": ("cmd", "Kiro（kiro-cli）命令"),
    "kiro_model": ("model", "Kiro 模型（留空用 Kiro 设置中的默认模型）"),
    "kiro_proxy": ("url", "Kiro 代理地址（留空不使用代理）"),
    "dsh_cmd": ("cmd", "dsh 命令"),
    "dsh_model": ("model", "dsh 模型（留空用 headless profile 默认）"),
    "codex_proxy": ("url", "Codex 代理地址"),
    "codex_cmd": ("cmd", "Codex CLI 命令"),
    "codex_model": ("model", "Codex 模型（留空跟随本机）"),
    "codex_effort": ("choice", "Codex 推理强度"),
    "wb_cmd": ("cmd", "WorkBuddy（codebuddy）命令"),
    "review_mode": ("choice", "独立审查"),
    "claude_cmd": ("cmd", "claude-bailian 命令（三种角色共用）"),
    "claude_model": ("model", "百炼主控和 Worker 模型（留空跟随命令）"),
    "review_model": ("model", "审查员模型（留空用命令自带的默认模型）"),
    "review_timeout_s": ("int", "审查超时（秒）"),
    "review_fix_rounds": ("int", "审查不通过时自动修复的轮数（0 表示不自动修复）"),
    "wb_permission_mode": ("choice", "WorkBuddy 权限模式"),
    "wb_model": ("model", "WorkBuddy 模型（留空用账号默认）"),
    "default_timeout_s": ("int", "默认超时（秒）"),
    "max_timeout_s": ("int", "最大超时（秒）"),
    "max_running": ("int", "百炼 / Codex / dsh / WorkBuddy 同时运行任务上限"),
    "max_kiro_running": ("int", "主控共享并发上限"),
    "patrol_interval_s": ("int", "自动巡检间隔（秒，0 表示关闭）"),
    "patrol_stall_s": ("int", "日志无进展多久算停滞（秒）"),
    "patrol_fail_threshold": ("int", "子任务失败几次算反复失败"),
    "patrol_cooldown_s": ("int", "同一异常再次提醒的冷却时间（秒）"),
    "patrol_notify": ("bool", "巡检发现异常或里程碑时提醒主控"),
}
MODEL_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
INT_RANGES = {"default_timeout_s": (1, 86400), "max_timeout_s": (1, 86400), "max_running": (1, 32), "max_kiro_running": (1, 8), "review_timeout_s": (60, 7200), "review_fix_rounds": (0, 5),
              "patrol_interval_s": (0, 3600), "patrol_stall_s": (30, 86400), "patrol_fail_threshold": (1, 20),
              "patrol_cooldown_s": (0, 86400)}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    home: Path
    allowed_roots: tuple[Path, ...]
    kiro_cmd: list[str] = field(default_factory=list)
    kiro_model: str = ""
    kiro_proxy: str = ""
    # Kiro 在这个目录运行，才能加载其中的 .kiro（agent、MCP 配置、编排规则）
    kiro_workspace: Path = DEFAULT_ROOT
    kiro_write_scope: str = "target"
    read_only_roots: tuple[Path, ...] = ()
    # Plan3 B1：千机管理的工作根目录，下设 development / review / acceptance / temp / archive；None 表示未启用
    agentpilot_root: Path | None = None
    # 任何 agent 都不能写的目录；None 表示用默认值（agent-hub 自身 + Kiro 运行目录下的 .kiro）
    protected_roots: tuple[Path, ...] | None = None
    allow_workspace_target: bool = False
    kiro_sandbox: bool = True
    dsh_cmd: list[str] = field(default_factory=list)
    dsh_model: str = ""
    codex_cmd: list[str] = field(default_factory=default_command)
    codex_proxy: str = ""
    codex_model: str = ""
    codex_effort: str = ""
    wb_cmd: list[str] = field(default_factory=list)
    wb_permission_mode: str = "acceptEdits"
    wb_model: str = ""
    review_mode: str = "changed"
    claude_cmd: list[str] = field(default_factory=list)
    claude_model: str = "qwen4-max"
    review_model: str = "qwen4-max"
    review_timeout_s: int = 900
    review_fix_rounds: int = 2
    default_timeout_s: int = 1800
    max_timeout_s: int = 7200
    max_running: int = 4
    max_kiro_running: int = 2
    # 自动巡检：主控的 Runner 按间隔做本地检查，只记录和提醒，不杀进程、不派发
    patrol_interval_s: int = 60
    patrol_stall_s: int = 600
    patrol_fail_threshold: int = 3
    patrol_cooldown_s: int = 600
    patrol_notify: bool = True
    # 传给 worker 的额外环境变量（密钥），repr=False 防止被打印出来
    extra_env: dict[str, str] = field(default_factory=dict, repr=False)


def home_dir() -> Path:
    return Path(os.environ.get("AGENT_HUB_HOME", Path.home() / ".agent-hub")).expanduser()


def config_file() -> Path:
    return home_dir() / "config.json"


def env_file() -> Path:
    default = Path(__file__).resolve().parents[2] / ".env.local"
    return Path(os.environ.get("AGENT_HUB_ENV_FILE", default)).expanduser()


def steering_file() -> Path:
    default = DEFAULT_ROOT / ".kiro/steering/agent-orchestration.md"
    return Path(os.environ.get("AGENT_HUB_STEERING_FILE", default)).expanduser()


# ---------- env 文件（密钥） ----------

def read_env_file(path: Path | None = None) -> dict[str, str]:
    path = path or env_file()
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip("'\"")
        if value:
            result[key] = value
    return result


def set_secret(key: str, value: str | None) -> None:
    """写入或删除 env 文件中的一个密钥，保留文件中的其他行和注释。"""
    if key not in SECRET_KEYS:
        raise ConfigError(f"不支持的密钥: {key}")
    if value is not None:
        value = value.strip()
        if not value or any(c in value for c in "\r\n\"'"):
            raise ConfigError("密钥不能为空，也不能包含换行或引号")
    path = env_file()
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept = [ln for ln in lines if ln.strip().removeprefix("export ").split("=", 1)[0].strip() != key]
    if value is not None:
        kept.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, "\n".join(kept) + "\n")


def secret_status() -> dict[str, str]:
    """只返回来源，不返回内容。"""
    file_env = read_env_file()
    status = {}
    for key in SECRET_KEYS:
        if os.environ.get(key):
            status[key] = "process_env"
        elif key in file_env:
            status[key] = "env_file"
        else:
            status[key] = "missing"
    return status


# ---------- config.json（非密钥配置） ----------

def _default_dsh() -> list[str]:
    if found := shutil.which("dsh"):
        return [found]
    return [DSH_APP_BIN]


def _default_kiro() -> list[str]:
    return [shutil.which("kiro-cli") or KIRO_BIN]


def _default_claude() -> list[str]:
    return [shutil.which("claude-bailian") or str(Path.home() / ".local/bin/claude-bailian")]


def _default_workbuddy() -> list[str]:
    if found := shutil.which("codebuddy"):
        return [found]
    node = os.environ.get("AGENT_HUB_NODE") or shutil.which("node") or "node"
    return [node, WB_APP_CLI]


def _env_layer() -> dict:
    env = os.environ
    layer: dict = {}
    if env.get("AGENT_HUB_ALLOWED_ROOTS"):
        layer["allowed_roots"] = [p for p in env["AGENT_HUB_ALLOWED_ROOTS"].split(":") if p]
    if "AGENT_HUB_PROTECTED_ROOTS" in env:
        layer["protected_roots"] = [p for p in env["AGENT_HUB_PROTECTED_ROOTS"].split(":") if p]
    if env.get("AGENT_HUB_KIRO_SANDBOX"):
        layer["kiro_sandbox"] = env["AGENT_HUB_KIRO_SANDBOX"]
    if env.get("AGENT_HUB_ALLOW_WORKSPACE_TARGET"):
        layer["allow_workspace_target"] = env["AGENT_HUB_ALLOW_WORKSPACE_TARGET"]
    if env.get("AGENT_HUB_KIRO_WORKSPACE"):
        layer["kiro_workspace"] = env["AGENT_HUB_KIRO_WORKSPACE"]
    if env.get("AGENT_HUB_KIRO_WRITE_SCOPE"):
        layer["kiro_write_scope"] = env["AGENT_HUB_KIRO_WRITE_SCOPE"]
    if "AGENT_HUB_AGENTPILOT_ROOT" in env:
        layer["agentpilot_root"] = env["AGENT_HUB_AGENTPILOT_ROOT"]
    if "AGENT_HUB_READ_ONLY_ROOTS" in env:
        layer["read_only_roots"] = [p for p in env["AGENT_HUB_READ_ONLY_ROOTS"].split(":") if p]
    if env.get("AGENT_HUB_KIRO_CMD"):
        layer["kiro_cmd"] = env["AGENT_HUB_KIRO_CMD"]
    if "AGENT_HUB_KIRO_PROXY" in env:
        layer["kiro_proxy"] = env["AGENT_HUB_KIRO_PROXY"]
    if "AGENT_HUB_KIRO_MODEL" in env:
        layer["kiro_model"] = env["AGENT_HUB_KIRO_MODEL"]
    if env.get("AGENT_HUB_DSH_CMD"):
        layer["dsh_cmd"] = env["AGENT_HUB_DSH_CMD"]
    if env.get("AGENT_HUB_CLAUDE_CMD"):
        layer["claude_cmd"] = env["AGENT_HUB_CLAUDE_CMD"]
    if "AGENT_HUB_CLAUDE_MODEL" in env:
        layer["claude_model"] = env["AGENT_HUB_CLAUDE_MODEL"]
    if "AGENT_HUB_REVIEW_MODEL" in env:
        layer["review_model"] = env["AGENT_HUB_REVIEW_MODEL"]
    if env.get("AGENT_HUB_REVIEW_MODE"):
        layer["review_mode"] = env["AGENT_HUB_REVIEW_MODE"]
    for name in ("codex_cmd", "codex_model", "codex_effort", "codex_proxy"):
        if value := env.get("AGENT_HUB_" + name.upper()):
            layer[name] = value
    if env.get("AGENT_HUB_WB_CMD"):
        layer["wb_cmd"] = env["AGENT_HUB_WB_CMD"]
    if env.get("AGENT_HUB_WB_PERMISSION_MODE"):
        layer["wb_permission_mode"] = env["AGENT_HUB_WB_PERMISSION_MODE"]
    if "AGENT_HUB_DSH_MODEL" in env:
        layer["dsh_model"] = env["AGENT_HUB_DSH_MODEL"]
    if "AGENT_HUB_WB_MODEL" in env:
        layer["wb_model"] = env["AGENT_HUB_WB_MODEL"]
    for name, var in (("default_timeout_s", "AGENT_HUB_DEFAULT_TIMEOUT_S"),
                      ("max_timeout_s", "AGENT_HUB_MAX_TIMEOUT_S"),
                      ("max_running", "AGENT_HUB_MAX_RUNNING"),
                      ("max_kiro_running", "AGENT_HUB_MAX_KIRO_RUNNING"),
                      ("review_fix_rounds", "AGENT_HUB_REVIEW_FIX_ROUNDS"),
                      ("patrol_interval_s", "AGENT_HUB_PATROL_INTERVAL_S"),
                      ("patrol_stall_s", "AGENT_HUB_PATROL_STALL_S"),
                      ("patrol_fail_threshold", "AGENT_HUB_PATROL_FAIL_THRESHOLD"),
                      ("patrol_cooldown_s", "AGENT_HUB_PATROL_COOLDOWN_S"),
                      ("patrol_notify", "AGENT_HUB_PATROL_NOTIFY")):
        if env.get(var):
            layer[name] = env[var]
    return layer


def _defaults() -> dict:
    return {
        "allowed_roots": [str(DEFAULT_ROOT)],
        "kiro_cmd": shlex.join(_default_kiro()),
        "kiro_workspace": str(DEFAULT_ROOT),
        "kiro_write_scope": "target",
        "read_only_roots": [],
        "agentpilot_root": "",
        "protected_roots": [str(HUB_ROOT), str(DEFAULT_ROOT / ".kiro")],
        "allow_workspace_target": False,
        "kiro_sandbox": True,
        "kiro_model": "",
        "kiro_proxy": "",
        "dsh_cmd": shlex.join(_default_dsh()),
        "dsh_model": "",
        "codex_cmd": shlex.join(default_command()),
        "codex_proxy": "",
        "codex_model": "",
        "codex_effort": "",
        "wb_cmd": shlex.join(_default_workbuddy()),
        "wb_permission_mode": "acceptEdits",
        "wb_model": "",
        "review_mode": "changed",
        "claude_cmd": shlex.join(_default_claude()),
        "claude_model": "qwen4-max",
        "review_model": "qwen4-max",
        "review_timeout_s": 900,
        "review_fix_rounds": 2,
        "default_timeout_s": 1800,
        "max_timeout_s": 7200,
        "max_running": 4,
        "max_kiro_running": 2,
        "patrol_interval_s": 60,
        "patrol_stall_s": 600,
        "patrol_fail_threshold": 3,
        "patrol_cooldown_s": 600,
        "patrol_notify": True,
    }


def read_config_file() -> dict:
    path = config_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} 不是合法的 JSON: {exc}") from exc
    return {k: v for k, v in data.items() if k in EDITABLE} if isinstance(data, dict) else {}


def validate(values: dict) -> dict:
    """校验并规范化可编辑字段，返回规范化后的值。出错时抛 ConfigError。"""
    out: dict = {}
    for name, value in values.items():
        if name not in EDITABLE:
            raise ConfigError(f"不可修改的字段: {name}")
        kind = EDITABLE[name][0]
        if kind in ("paths", "paths?"):
            items = value if isinstance(value, list) else str(value).split(":")
            roots = []
            for item in (str(i).strip() for i in items):
                if not item:
                    continue
                p = Path(item).expanduser()
                if not p.is_absolute():
                    raise ConfigError(f"目录必须是绝对路径: {item}")
                p = p.resolve()
                if p == Path("/") or p == Path.home().resolve():
                    raise ConfigError(f"范围过大，不允许把 {p} 设为工作根目录")
                if not p.is_dir():
                    raise ConfigError(f"目录不存在: {p}")
                roots.append(str(p))
            if not roots and kind == "paths":
                raise ConfigError("至少需要一个允许的工作目录")
            out[name] = roots
        elif kind == "bool":
            if isinstance(value, bool):
                out[name] = value
            elif str(value).strip().lower() in ("true", "1", "on", "yes"):
                out[name] = True
            elif str(value).strip().lower() in ("false", "0", "off", "no", ""):
                out[name] = False
            else:
                raise ConfigError(f"{name} 只能是 true 或 false")
        elif kind == "url":
            url = str(value or "").strip()
            if url and not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?/?", url):
                raise ConfigError(f"{name} 格式应为 http://主机:端口，例如 http://127.0.0.1:7897（不支持 socks5）")
            out[name] = url.rstrip("/")
        elif kind == "dir?" and not str(value or "").strip():
            out[name] = ""
        elif kind in ("dir", "dir?"):
            p = Path(str(value).strip()).expanduser()
            if not p.is_absolute():
                raise ConfigError(f"{name} 必须是绝对路径")
            p = p.resolve()
            if not p.is_dir():
                raise ConfigError(f"目录不存在: {p}")
            out[name] = str(p)
        elif kind == "cmd":
            try:
                parts = shlex.split(str(value))
            except ValueError as exc:
                raise ConfigError(f"{name} 解析失败: {exc}") from exc
            if not parts:
                raise ConfigError(f"{name} 不能为空")
            missing = [p for p in parts if p.startswith("/") and not Path(p).exists()]
            if missing:
                raise ConfigError(f"{name} 中的路径不存在: {', '.join(missing)}")
            out[name] = shlex.join(parts)
        elif kind == "choice":
            options = CHOICES.get(name) or PERMISSION_MODES
            if value not in options:
                raise ConfigError(f"{name} 只能是: {', '.join(options)}")
            out[name] = value
        elif kind == "model":
            model = str(value).strip()
            if model:
                # dsh 的模型写成 provider/model；workbuddy 只写模型 ID
                parts = model.split("/") if name == "dsh_model" else [model]
                if name == "dsh_model" and len(parts) != 2:
                    raise ConfigError(f"{name} 的格式是 provider/model，例如 bailian/qwen4-max")
                if not all(MODEL_PART_RE.match(p) for p in parts):
                    raise ConfigError(f"{name} 只能包含字母、数字和 . _ : -，每段不超过 64 个字符")
            out[name] = model
        elif kind == "int":
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"{name} 必须是整数") from exc
            lo, hi = INT_RANGES[name]
            if not lo <= number <= hi:
                raise ConfigError(f"{name} 必须在 {lo} 到 {hi} 之间")
            out[name] = number
    return out


def effective_config() -> dict:
    """每个可编辑字段的当前生效值和来源（default / env / config_file）。"""
    layers = (("default", _defaults()), ("env", _env_layer()), ("config_file", read_config_file()))
    result = {}
    for name, (kind, label) in EDITABLE.items():
        value, source = None, "default"
        for src, layer in layers:
            if name in layer:
                value, source = layer[name], src
        result[name] = {"value": value, "source": source, "label": label, "type": kind}
    result["wb_permission_mode"]["choices"] = list(PERMISSION_MODES)
    result["kiro_write_scope"]["choices"] = list(WRITE_SCOPES)
    result["review_mode"]["choices"] = list(REVIEW_MODES)
    result["codex_effort"]["choices"] = list(CHOICES["codex_effort"])
    return result


def save_config(updates: dict) -> dict:
    """把 updates 合并进 config.json。值为 None 表示删除覆盖、恢复到环境变量或默认值。"""
    current = read_config_file()
    to_set = validate({k: v for k, v in updates.items() if v is not None})
    for name in updates:
        if name not in EDITABLE:
            raise ConfigError(f"不可修改的字段: {name}")
        if updates[name] is None:
            current.pop(name, None)
    current.update(to_set)
    merged = {name: item["value"] for name, item in effective_config().items()}
    merged.update(current)
    if int(merged["default_timeout_s"]) > int(merged["max_timeout_s"]):
        raise ConfigError("默认超时不能大于最大超时")
    allowed = [Path(p).resolve() for p in _as_list(merged["allowed_roots"])]
    for ro in (Path(p).resolve() for p in _as_list(merged["read_only_roots"])):
        if any(ro == a or ro.is_relative_to(a) or a.is_relative_to(ro) for a in allowed):
            raise ConfigError(f"只读目录 {ro} 和允许的工作目录重叠，worker 会在里面写文件；请从其中一边去掉")
    check_agentpilot_root(merged.get("agentpilot_root"), allowed, _as_list(merged["read_only_roots"]),
                          _as_list(merged["protected_roots"]))
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(current, ensure_ascii=False, indent=2) + "\n")
    return effective_config()


PROXY_VARS = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
# 标记代理是 agent-hub 为 Kiro 注入的：Kiro 拉起的 MCP server 会继承它，再派给 dsh / workbuddy 时据此去掉
PROXY_MARK = "AGENT_HUB_PROXY_INJECTED"


def kiro_env(settings: "Settings") -> dict[str, str]:
    """启动 Kiro 时额外设置的环境变量。只设 http/https 代理（dsh 不支持 socks），并清掉 all_proxy。"""
    if not settings.kiro_proxy:
        return {}
    p = settings.kiro_proxy
    return {"http_proxy": p, "https_proxy": p, "HTTP_PROXY": p, "HTTPS_PROXY": p, "all_proxy": "", "ALL_PROXY": "",
            PROXY_MARK: "1"}


def merge_env(base: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """合并环境变量；extra 中值为空字符串的键表示删除。"""
    out = {**base, **extra}
    return {k: v for k, v in out.items() if not (k in extra and extra[k] == "")}


def worker_env(base: dict[str, str]) -> dict[str, str]:
    """dsh / workbuddy 的环境：如果代理是 agent-hub 为 Kiro 注入的，去掉它，让 worker 直连。"""
    if base.get(PROXY_MARK) != "1":
        return base
    return {k: v for k, v in base.items() if k not in PROXY_VARS and k != PROXY_MARK}


def check_agentpilot_root(value, allowed, read_only=(), protected=()) -> None:
    """千机工作根目录与正式项目目录分开：不能是用户主目录或 /，不能与允许的工作目录、只读或受保护目录互相包含。"""
    if not value:
        return
    root = Path(str(value)).expanduser().resolve()
    if root in (Path("/"), Path.home().resolve()):
        raise ConfigError(f"范围过大，不允许把 {root} 设为千机工作根目录")
    for kind, paths in (("允许的工作目录", allowed), ("只读参考目录", read_only), ("受保护目录", protected)):
        for other in (Path(p).expanduser().resolve() for p in paths):
            if root == other or root.is_relative_to(other) or other.is_relative_to(root):
                raise ConfigError(f"千机工作根目录 {root} 与{kind} {other} 重叠，请选择单独的目录")


def protected_dirs(settings: "Settings") -> list[Path]:
    """任何 agent 都不能写的目录。在配置页“受保护目录”里设置，默认是 agent-hub 自身和 Kiro 运行目录下的 .kiro。"""
    if settings.protected_roots is None:
        return [HUB_ROOT, settings.kiro_workspace / ".kiro"]
    return list(settings.protected_roots)


def _to_bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "on", "yes")


def _as_list(v) -> list[str]:
    return [p for p in (v if isinstance(v, list) else str(v or "").split(":")) if p]


def load_settings() -> Settings:
    values = {name: item["value"] for name, item in effective_config().items()}
    file_env = read_env_file()
    extra_env = {k: file_env[k] for k in SECRET_KEYS if k in file_env and not os.environ.get(k)}
    roots = values["allowed_roots"]
    if isinstance(roots, str):
        roots = roots.split(":")
    return Settings(
        home=home_dir(),
        allowed_roots=tuple(Path(p).expanduser().resolve() for p in roots if p),
        kiro_cmd=shlex.split(values["kiro_cmd"]),
        kiro_workspace=Path(values["kiro_workspace"]).expanduser().resolve(),
        kiro_write_scope=str(values["kiro_write_scope"]),
        read_only_roots=tuple(Path(p).expanduser().resolve() for p in _as_list(values["read_only_roots"])),
        agentpilot_root=Path(values["agentpilot_root"]).expanduser().resolve() if values.get("agentpilot_root") else None,
        protected_roots=tuple(Path(p).expanduser().resolve() for p in _as_list(values["protected_roots"])),
        allow_workspace_target=_to_bool(values["allow_workspace_target"]),
        kiro_sandbox=_to_bool(values["kiro_sandbox"]),
        kiro_model=str(values["kiro_model"] or "").strip(),
        kiro_proxy=str(values["kiro_proxy"] or "").strip(),
        dsh_cmd=shlex.split(values["dsh_cmd"]),
        dsh_model=str(values["dsh_model"] or "").strip(),
        codex_cmd=shlex.split(values["codex_cmd"]),
        codex_proxy=values["codex_proxy"],
        codex_model=values["codex_model"],
        codex_effort=values["codex_effort"],
        wb_cmd=shlex.split(values["wb_cmd"]),
        wb_permission_mode=str(values["wb_permission_mode"]),
        wb_model=str(values["wb_model"] or "").strip(),
        review_mode=str(values["review_mode"]),
        claude_cmd=shlex.split(values["claude_cmd"]),
        claude_model=str(values["claude_model"] or "").strip(),
        review_model=str(values["review_model"] or "").strip(),
        review_timeout_s=int(values["review_timeout_s"]),
        review_fix_rounds=int(values["review_fix_rounds"]),
        default_timeout_s=int(values["default_timeout_s"]),
        max_timeout_s=int(values["max_timeout_s"]),
        max_running=int(values["max_running"]),
        max_kiro_running=int(values["max_kiro_running"]),
        patrol_interval_s=int(values["patrol_interval_s"]),
        patrol_stall_s=int(values["patrol_stall_s"]),
        patrol_fail_threshold=int(values["patrol_fail_threshold"]),
        patrol_cooldown_s=int(values["patrol_cooldown_s"]),
        patrol_notify=_to_bool(values["patrol_notify"]),
        extra_env=extra_env,
    )


def _atomic_write(path: Path, text: str) -> None:
    """保留旧接口，使用公共 atomic_write（private=True）。"""
    atomic_write(path, text, private=True)
