"""业务决策记忆与偏好设置。

决策记忆存储在 settings.home/preferences.json，包含：
- decisions: 业务决策记录，按问题哈希索引
- 每条记录包含：问题、答复、来源、范围、有效期、项目

D3 需求：
- 决策卡正常回答可选仅本次/本任务/本项目
- 历史匹配按问题和项目、范围、有效期显示建议、来源
- 可撤销
- L3 不套用历史决策
- 兼容旧数据
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from functools import wraps
from pathlib import Path

# 决策范围
SCOPE_SESSION = "session"  # 仅本次
SCOPE_TASK = "task"        # 本任务
SCOPE_PROJECT = "project"  # 本项目

VALID_SCOPES = (SCOPE_SESSION, SCOPE_TASK, SCOPE_PROJECT)

# 默认有效期（秒）
DEFAULT_EXPIRY = {
    SCOPE_SESSION: 0,      # 会话结束即失效
    SCOPE_TASK: 86400 * 7,  # 7 天
    SCOPE_PROJECT: 86400 * 30,  # 30 天
}


def _hash_question(question: str) -> str:
    """将问题文本标准化后计算哈希，用于匹配相似问题。"""
    normalized = " ".join(question.casefold().split()).rstrip("。?？")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


def _preferences_path(settings) -> Path:
    return settings.home / "preferences.json"


def _load_preferences(settings) -> dict:
    """加载偏好设置，返回空结构如果文件不存在。"""
    path = _preferences_path(settings)
    if not path.exists():
        return {"decisions": {}, "history": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"decisions": {}, "history": []}
        data.setdefault("decisions", {})
        data.setdefault("history", [])
        return data
    except (json.JSONDecodeError, OSError):
        return {"decisions": {}, "history": []}


def _save_preferences(settings, prefs: dict) -> None:
    """保存偏好设置到文件。"""
    path = _preferences_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    from ..config import _atomic_write
    _atomic_write(path, json.dumps(prefs, ensure_ascii=False))


def _serialized(fn):
    @wraps(fn)
    def write(settings, *args, **kwargs):
        from ..intervention import locked
        path = _preferences_path(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        with locked(path):
            return fn(settings, *args, **kwargs)
    return write


@_serialized
def record_decision(settings, question: str, answer: str, scope: str,
                    project: str | None = None, main_id: str | None = None,
                    source: str = "user") -> dict:
    """记录业务决策。

    Args:
        settings: 配置对象
        question: 问题文本
        answer: 答复内容
        scope: 决策范围（session/task/project）
        project: 项目路径（可选）
        main_id: 主任务 ID（可选）
        source: 决策来源（user/controller）

    Returns:
        记录的决策条目
    """
    if scope not in VALID_SCOPES:
        raise ValueError(f"scope 必须是 {VALID_SCOPES} 之一")

    prefs = _load_preferences(settings)
    qhash = _hash_question(question)
    now = time.time()

    entry = {
        "id": "pref-" + uuid.uuid4().hex,
        "question": question,
        "answer": answer,
        "scope": scope,
        "project": project,
        "main_id": main_id,
        "source": source,
        "created_at": now,
        "expires_at": now + DEFAULT_EXPIRY.get(scope, 86400 * 7) if scope != SCOPE_SESSION else None,
        "revoked": False,
    }

    # 按问题哈希存储
    if qhash not in prefs["decisions"]:
        prefs["decisions"][qhash] = []
    prefs["decisions"][qhash].append(entry)

    # 添加到历史记录
    prefs["history"].append({
        "action": "record",
        "id": entry["id"],
        "at": now,
    })

    _save_preferences(settings, prefs)
    return entry


def find_matching_decision(settings, question: str, project: str | None = None, main_id=None) -> dict | None:
    """查找匹配的历史决策。

    优先级：
    1. 当前项目内同一主任务的有效决策
    2. 当前项目的有效项目级决策

    Args:
        settings: 配置对象
        question: 问题文本
        project: 当前项目路径

    Returns:
        匹配的决策条目，或 None
    """
    prefs = _load_preferences(settings)
    qhash = _hash_question(question)

    if qhash not in prefs["decisions"]:
        return None

    now = time.time()
    candidates = []

    for entry in prefs["decisions"][qhash]:
        if entry.get("revoked"):
            continue
        expires = entry.get("expires_at")
        if expires and now > expires:
            continue
        if not project or project != entry.get("project"):
            continue
        if entry.get("scope") == SCOPE_TASK and main_id and entry.get("main_id") == main_id:
            candidates.append(entry)
        elif entry.get("scope") == SCOPE_PROJECT:
            candidates.append(entry)
    return max(candidates, key=lambda e: (e["scope"] == SCOPE_TASK, e["created_at"]), default=None)


@_serialized
def revoke_decision(settings, decision_id: str) -> bool:
    """撤销决策记录。

    Args:
        settings: 配置对象
        decision_id: 决策 ID

    Returns:
        是否成功撤销
    """
    prefs = _load_preferences(settings)

    for qhash, entries in prefs["decisions"].items():
        for entry in entries:
            if entry.get("id") == decision_id:
                entry["revoked"] = True
                prefs["history"].append({
                    "action": "revoke",
                    "id": decision_id,
                    "at": time.time(),
                })
                _save_preferences(settings, prefs)
                return True

    return False


def list_decisions(settings, project: str | None = None, include_revoked: bool = False) -> list[dict]:
    """列出所有决策记录。

    Args:
        settings: 配置对象
        project: 筛选项目（可选）
        include_revoked: 是否包含已撤销的记录

    Returns:
        决策记录列表
    """
    prefs = _load_preferences(settings)
    result = []

    for entries in prefs["decisions"].values():
        for entry in entries:
            if not include_revoked and entry.get("revoked"):
                continue
            if project and entry.get("project") and entry.get("project") != project:
                continue
            result.append(entry)

    # 按创建时间倒序
    result.sort(key=lambda e: e.get("created_at", 0), reverse=True)
    return result


def get_decision_stats(settings) -> dict:
    """获取决策统计信息。

    Returns:
        包含总数、各范围数量、撤销数量等统计
    """
    prefs = _load_preferences(settings)
    stats = {
        "total": 0,
        "by_scope": {scope: 0 for scope in VALID_SCOPES},
        "revoked": 0,
        "expired": 0,
    }

    now = time.time()
    for entries in prefs["decisions"].values():
        for entry in entries:
            stats["total"] += 1
            scope = entry.get("scope")
            if scope in stats["by_scope"]:
                stats["by_scope"][scope] += 1
            if entry.get("revoked"):
                stats["revoked"] += 1
            elif entry.get("expires_at") and now > entry["expires_at"]:
                stats["expired"] += 1

    return stats


def check_decision_applicable(entry: dict, level: str | None = None) -> tuple[bool, str]:
    """检查决策是否适用于当前场景。

    L3 审批决策不可套用历史记录。

    Args:
        entry: 决策记录
        level: 当前决策级别

    Returns:
        (是否适用, 原因说明)
    """
    if entry.get("revoked"):
        return False, "已撤销"

    if level == "L3":
        return False, "L3 操作审批不可套用历史决策"

    expires = entry.get("expires_at")
    if expires and time.time() > expires:
        return False, "已过期"

    return True, "适用"


# API 兼容性函数
def preferences_get(settings) -> dict:
    """API: 获取偏好设置。"""
    prefs = _load_preferences(settings)
    return {
        "decisions": list_decisions(settings),
        "stats": get_decision_stats(settings),
    }


def preferences_record(settings, body: dict) -> dict:
    """API: 记录决策。"""
    question = body.get("question")
    answer = body.get("answer")
    scope = body.get("scope", SCOPE_TASK)
    project = body.get("project")
    main_id = body.get("main_id")

    if not question or not answer:
        raise ValueError("question 和 answer 必填")

    entry = record_decision(settings, question, answer, scope, project, main_id)
    return {"entry": entry, "stats": get_decision_stats(settings)}


def preferences_revoke(settings, decision_id: str) -> dict:
    """API: 撤销决策。"""
    success = revoke_decision(settings, decision_id)
    if not success:
        raise ValueError(f"决策不存在: {decision_id}")
    return {"success": True, "stats": get_decision_stats(settings)}
