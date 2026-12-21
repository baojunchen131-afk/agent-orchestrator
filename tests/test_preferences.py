"""D3 偏好设置与决策记忆测试。"""
import os
import tempfile
import json
import time
import pytest
from unittest.mock import MagicMock
from agent_hub.preferences import (
    record_decision,
    find_matching_decision,
    revoke_decision,
    check_decision_applicable,
    SCOPE_SESSION,
    SCOPE_TASK,
    SCOPE_PROJECT,
)


@pytest.fixture
def mock_settings():
    """创建模拟的 settings 对象。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        settings = MagicMock()
        settings.home = type("Path", (), {"__truediv__": lambda self, p: type("Path", (), {
            "exists": lambda: False,
            "read_text": lambda encoding: "{}",
            "write_text": lambda content, encoding: None,
            "parent": type("Path", (), {"mkdir": lambda parents, exist_ok: None})(),
            "__str__": lambda: os.path.join(tmpdir, "preferences.json")
        })()})()
        # 使用真实路径
        from pathlib import Path
        prefs_path = Path(tmpdir) / "preferences.json"
        settings.home = Path(tmpdir)
        yield settings


def test_record_decision_basic(mock_settings):
    """测试基本决策记录。"""
    result = record_decision(
        settings=mock_settings,
        question="是否删除旧日志？",
        answer="删除 7 天前的日志",
        scope=SCOPE_PROJECT,
        project="/tmp/test-project",
    )
    assert result is not None
    assert "id" in result
    assert result["question"] == "是否删除旧日志？"
    assert result["answer"] == "删除 7 天前的日志"
    assert result["scope"] == SCOPE_PROJECT
    assert result["source"] == "user"


def test_record_decision_with_main_id(mock_settings):
    """测试带主任务 ID 的决策记录。"""
    result = record_decision(
        settings=mock_settings,
        question="如何处理日志文件？",
        answer="压缩后归档",
        scope=SCOPE_TASK,
        project="/tmp/test-project",
        main_id="main-123",
    )
    assert result is not None
    assert result["main_id"] == "main-123"


def test_find_matching_decision_exact(mock_settings):
    """测试精确匹配历史决策。"""
    # 先记录一个决策
    record_decision(
        settings=mock_settings,
        question="是否启用调试模式？",
        answer="是",
        scope=SCOPE_PROJECT,
        project="/tmp/test-project",
    )

    # 查找匹配
    match = find_matching_decision(
        settings=mock_settings,
        question="是否启用调试模式？",
        project="/tmp/test-project",
    )
    assert match is not None
    assert match["answer"] == "是"


def test_find_matching_decision_project_isolation(mock_settings):
    """测试项目隔离。"""
    record_decision(
        settings=mock_settings,
        question="是否提交代码？",
        answer="是",
        scope=SCOPE_PROJECT,
        project="/tmp/project-a",
    )

    # 不同项目不应匹配
    match = find_matching_decision(
        settings=mock_settings,
        question="是否提交代码？",
        project="/tmp/project-b",
    )
    assert match is None


def test_revoke_decision(mock_settings):
    """测试撤销决策。"""
    result = record_decision(
        settings=mock_settings,
        question="测试决策",
        answer="测试答案",
        scope=SCOPE_SESSION,
        project="/tmp/test-project",
    )

    decision_id = result["id"]

    # 撤销
    success = revoke_decision(mock_settings, decision_id)
    assert success

    # 撤销后不应能找到
    match = find_matching_decision(
        settings=mock_settings,
        question="测试决策",
        project="/tmp/test-project",
    )
    assert match is None


def test_check_decision_applicable_session():
    """测试 session 范围决策适用性。"""
    decision = {
        "scope": SCOPE_SESSION,
        "project": "/tmp/test-project",
    }

    # session 范围的决策应该适用
    applicable, reason = check_decision_applicable(decision)
    assert applicable
    assert reason == "适用"


def test_check_decision_applicable_task():
    """测试 task 范围决策适用性。"""
    decision = {
        "scope": SCOPE_TASK,
        "project": "/tmp/test-project",
    }

    # task 范围的决策应该适用
    applicable, reason = check_decision_applicable(decision)
    assert applicable
    assert reason == "适用"


def test_check_decision_applicable_project():
    """测试 project 范围决策适用性。"""
    decision = {
        "scope": SCOPE_PROJECT,
        "project": "/tmp/test-project",
    }

    # project 范围的决策应该适用
    applicable, reason = check_decision_applicable(decision)
    assert applicable
    assert reason == "适用"


def test_check_decision_applicable_revoked():
    """测试已撤销决策不适用。"""
    decision = {
        "scope": SCOPE_PROJECT,
        "project": "/tmp/test-project",
        "revoked": True,
    }

    applicable, reason = check_decision_applicable(decision)
    assert not applicable
    assert "撤销" in reason


def test_check_decision_applicable_l3_excluded():
    """测试 L3 决策不套用。"""
    # L3 决策（操作审批）即使保存了也不应被套用
    decision = {
        "scope": SCOPE_PROJECT,
        "project": "/tmp/test-project",
    }

    # L3 决策不应适用
    applicable, reason = check_decision_applicable(decision, level="L3")
    assert not applicable
    assert "L3" in reason


def test_check_decision_applicable_expired():
    """测试过期决策不适用。"""
    decision = {
        "scope": SCOPE_TASK,
        "project": "/tmp/test-project",
        "expires_at": time.time() - 3600,  # 1 小时前过期
    }

    applicable, reason = check_decision_applicable(decision)
    assert not applicable
    assert "过期" in reason


def test_scope_constants():
    """测试范围常量定义。"""
    assert SCOPE_SESSION == "session"
    assert SCOPE_TASK == "task"
    assert SCOPE_PROJECT == "project"


def test_invalid_scope(mock_settings):
    """测试无效范围抛出异常。"""
    with pytest.raises(ValueError):
        record_decision(
            settings=mock_settings,
            question="测试",
            answer="答案",
            scope="invalid",
        )


def test_source_orchestrator(mock_settings):
    """测试主控来源的决策。"""
    result = record_decision(
        settings=mock_settings,
        question="建议使用的分支名？",
        answer="feature/new-feature",
        scope=SCOPE_TASK,
        project="/tmp/test-project",
        source="orchestrator",
    )
    assert result["source"] == "orchestrator"


def test_task_only_never_leaks(mock_settings):
    record_decision(mock_settings, "颜色", "蓝", SCOPE_TASK, "/p", "a")
    assert find_matching_decision(mock_settings, "颜色", "/p", "a")["answer"] == "蓝"
    assert find_matching_decision(mock_settings, "颜色", "/p", "b") is None
    assert find_matching_decision(mock_settings, "颜色", "/q", "a") is None
