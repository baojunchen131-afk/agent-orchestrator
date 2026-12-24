"""读取两个 worker 当前可选的模型，供网页下拉框使用。

- dsh：解析 `dsh --profile headless --dump-config`，列出 llm-pi-ai 中配置的 provider/model，
  以及 profile 当前的默认模型（agent-default-model）。
- kiro：解析 `kiro-cli chat --list-models -f json`。
- workbuddy：解析 `codebuddy --help` 中 --model 的 "Currently supported: (...)"。
  这个列表来自已登录账号，未登录时可能不同。

结果缓存 10 分钟；读取失败时返回 error，网页仍可保留当前值。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

import yaml

from ..config import Settings, kiro_env, merge_env

CACHE_TTL_S = 600
_cache: dict[tuple, tuple[float, dict]] = {}


class _Loader(yaml.SafeLoader):
    """dump-config 里有 !!js 表达式，按普通字符串读取。"""


_Loader.add_multi_constructor("", lambda loader, suffix, node: loader.construct_scalar(node)
                              if isinstance(node, yaml.ScalarNode) else None)


def _run(argv: list[str], env: dict[str, str]) -> str:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                          env=merge_env(dict(os.environ), env))
    return proc.stdout + "\n" + proc.stderr


def parse_dsh_dump(text: str) -> dict:
    entries = yaml.load(text, Loader=_Loader) or []
    choices: list[str] = []
    default = ""
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("disabled") is True:
            continue
        cfg = entry.get("config") or {}
        if entry.get("id") == "llm-pi-ai":
            for provider, spec in (cfg.get("providers") or {}).items():
                for m in (spec or {}).get("models") or []:
                    if isinstance(m, dict) and m.get("id"):
                        choices.append(f"{provider}/{m['id']}")
        elif entry.get("id") == "agent-default-model" and cfg.get("provider") and cfg.get("model"):
            default = f"{cfg['provider']}/{cfg['model']}"
    if default and default not in choices:
        choices.insert(0, default)
    return {"default": default, "choices": choices}


def parse_wb_help(text: str) -> dict:
    match = re.search(r"--model <model>.*?Currently supported: \(([^)]*)\)", text, re.S)
    if not match:
        raise ValueError("codebuddy --help 中没有找到 --model 的可选值")
    choices = [c.strip() for c in match.group(1).split(",") if c.strip()]
    return {"default": "", "choices": choices}


def parse_kiro_models(text: str) -> dict:
    start = text.find("{")
    data = json.loads(text[start:]) if start != -1 else {}
    choices, labels = [], {}
    for m in data.get("models") or []:
        if isinstance(m, dict) and m.get("model_id"):
            choices.append(m["model_id"])
            rate = m.get("rate_multiplier")
            labels[m["model_id"]] = f"{m['model_id']}（{rate}x {m.get('rate_unit', '')}）".replace(" ）", "）") if rate else m["model_id"]
    return {"default": "", "choices": choices, "labels": labels}


def _cached(key: tuple, fn, refresh: bool) -> dict:
    now = time.time()
    if not refresh and key in _cache and now - _cache[key][0] < CACHE_TTL_S:
        return _cache[key][1]
    try:
        result = {**fn(), "error": None}
    except (OSError, subprocess.SubprocessError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        result = {"default": "", "choices": [], "error": f"读取模型列表失败: {exc}"}
    _cache[key] = (now, result)
    return result


def available_models(settings: Settings, refresh: bool = False) -> dict:
    dsh = _cached(("dsh", *settings.dsh_cmd),
                  lambda: parse_dsh_dump(_run([*settings.dsh_cmd, "--profile", "headless", "--dump-config"], {})),
                  refresh)
    wb = _cached(("workbuddy", *settings.wb_cmd),
                 lambda: parse_wb_help(_run([*settings.wb_cmd, "--help"], settings.extra_env)),
                 refresh)
    kiro = _cached(("kiro", settings.kiro_proxy, *settings.kiro_cmd),
                   lambda: parse_kiro_models(_run([*settings.kiro_cmd, "chat", "--list-models", "-f", "json"], kiro_env(settings))),
                   refresh)
    # 审查员（claude-bailian）走百炼的 Anthropic 兼容接口，没有列模型的命令；列出实测可用的
    review = {"default": "", "choices": ["qwen4-max", "qwen3.7-plus", "qwen3.8-flash"], "error": None}
    codex = {"default": settings.codex_model, "choices": [settings.codex_model] if settings.codex_model else [], "error": None}
    return {"codex": codex, "kiro": kiro, "dsh": dsh, "workbuddy": wb, "claude": review}
