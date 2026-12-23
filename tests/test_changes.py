"""追加需求功能的专项测试。"""
import json
import time

import pytest

from agent_hub.tasks import query

from agent_hub import changes, hub, main_detail
from agent_hub.config import Settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """创建测试配置。"""
    work = tmp_path / "work"
    work.mkdir()
    return Settings(
        home=tmp_path / "home",
        allowed_roots=(work.resolve(),),
    )


def _create_main_task(settings, main_id, state="running", has_acceptance=False):
    """创建模拟的主任务记录。"""
    tasks_dir = settings.home / "tasks"
    task_dir = tasks_dir / main_id
    task_dir.mkdir(parents=True)

    meta = {
        "id": main_id,
        "worker": "kiro",
        "prompt": "测试主任务",
        "cwd": str(settings.allowed_roots[0]),
        "created_at": time.time(),
    }

    if has_acceptance:
        meta["acceptance"] = {
            "version": 1,
            "reason": "",
            "items": [
                {"id": "A1", "text": "验收项1"},
                {"id": "A2", "text": "验收项2"},
                {"id": "A3", "text": "验收项3"},
            ]
        }

    (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    result = {"status": "running" if state == "running" else "succeeded"}
    if has_acceptance and state == "succeeded":
        result["acceptance"] = {
            "version": 1,
            "items": [
                {"id": "A1", "passed": True, "evidence": "证据1"},
                {"id": "A2", "passed": True, "evidence": "证据2"},
                {"id": "A3", "passed": False, "evidence": ""},
            ]
        }

    (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return meta


def test_append_requirement_creates_version(settings, monkeypatch):
    """追加需求后，版本号递增，原需求和变更原因保留。"""
    main_id = "20261221-120000-kiro-abc123"
    _create_main_task(settings, main_id, state="running")

    def mock_find(settings, mid):
        return {
            "main_id": main_id,
            "current_id": main_id,
            "state": "running",
            "is_running": True,
            "units": [],
            "progress": {"done": 0, "required": 0},
        }

    monkeypatch.setattr(main_detail, "find", mock_find)

    result = changes.append_requirement(
        main_id, "新增功能：用户登录", "业务需求变更", settings
    )

    assert result["status"] == changes.CHANGE_PENDING
    assert result["requirement_text"] == "新增功能：用户登录"
    assert result["reason"] == "业务需求变更"

    confirmed = changes.confirm_change(main_id, result["change_id"], settings)

    assert confirmed["status"] == changes.CHANGE_CONFIRMED
    assert confirmed["version"] == 1


def test_only_affected_acceptance_invalidated(settings, monkeypatch):
    """只有受影响的验收项失效，未受影响的保留。"""
    main_id = "20261221-120100-kiro-def456"
    _create_main_task(settings, main_id, state="running", has_acceptance=True)

    def mock_find(settings, mid):
        return {
            "main_id": main_id,
            "current_id": main_id,
            "state": "running",
            "is_running": True,
            "units": [],
            "progress": {"done": 0, "required": 1},
        }

    monkeypatch.setattr(main_detail, "find", mock_find)
    monkeypatch.setattr(query, "status", lambda d: {"status": "running"})
    monkeypatch.setattr(hub, "task_path", lambda tid, s: s.home / "tasks" / tid)

    result = changes.append_requirement(main_id, "追加需求", "测试原因", settings)

    assert len(result["invalidated_acceptance_items"]) > 0


def test_duplicate_confirmation_rejected(settings, monkeypatch):
    """防止重复确认。"""
    main_id = "20261221-120300-kiro-4d5e6f"
    _create_main_task(settings, main_id, state="running")

    def mock_find(settings, mid):
        return {
            "main_id": main_id,
            "current_id": main_id,
            "state": "running",
            "is_running": True,
            "units": [],
            "progress": {"done": 0, "required": 0},
        }

    monkeypatch.setattr(main_detail, "find", mock_find)

    result = changes.append_requirement(main_id, "需求", "原因", settings)
    changes.confirm_change(main_id, result["change_id"], settings)

    with pytest.raises(changes.ChangeError, match="没有待确认的变更"):
        changes.confirm_change(main_id, result["change_id"], settings)


def test_expired_change_rejected(settings, monkeypatch):
    """过期操作被拒绝。"""
    main_id = "20261221-120400-kiro-7a8b9c"
    _create_main_task(settings, main_id, state="running")

    def mock_find(settings, mid):
        return {
            "main_id": main_id,
            "current_id": main_id,
            "state": "running",
            "is_running": True,
            "units": [],
            "progress": {"done": 0, "required": 0},
        }

    monkeypatch.setattr(main_detail, "find", mock_find)

    result = changes.append_requirement(main_id, "需求", "原因", settings)

    # 模拟过期
    changes_path = changes._changes_file(settings, main_id)
    with changes.intervention.locked(changes_path):
        data = changes._load_changes(changes_path)
        data["pending_change"]["created_at"] = time.time() - 700
        changes._atomic_write(changes_path, data)

    with pytest.raises(changes.ChangeError, match="过期"):
        changes.confirm_change(main_id, result["change_id"], settings)


def test_preserved_items_remain(settings, monkeypatch):
    """已完成验收项可以保留。"""
    main_id = "20261221-120200-kiro-1a2b3c"
    _create_main_task(settings, main_id, state="succeeded", has_acceptance=True)

    def mock_find(settings, mid):
        return {
            "main_id": main_id,
            "current_id": main_id,
            "state": "running",
            "is_running": True,
            "units": [],
            "progress": {"done": 1, "required": 1},
        }

    monkeypatch.setattr(main_detail, "find", mock_find)
    monkeypatch.setattr(query, "status", lambda d: {
        "status": "succeeded",
        "acceptance": {"version": 1, "items": [
            {"id": "A1", "passed": True, "evidence": "证据"},
            {"id": "A2", "passed": True, "evidence": "证据"},
        ]}
    })
    monkeypatch.setattr(hub, "task_path", lambda tid, s: s.home / "tasks" / tid)

    result = changes.append_requirement(main_id, "追加需求", "测试原因", settings)
    assert len(result["preserved_acceptance_items"]) > 0


def test_plan_diff_retains_original_and_avoids_duplicate_checks(settings, monkeypatch):
    mid = "20261221-120200-kiro-1a2b3c"
    _create_main_task(settings, mid, has_acceptance=True)
    row = dict(current_id=mid,state="running",prompt="缩略",
               units=[dict(unit_id="U1",title="结算"),dict(unit_id="U2",done=True)])
    monkeypatch.setattr(main_detail, "find", lambda *_: row)
    with pytest.raises(changes.ChangeError, match="重复"):
        changes.append_requirement(mid, "验收项1", "原因", settings)
    preview = changes.append_requirement(mid, "新增 U20", "原因", settings)
    assert "测试主任务" in preview["diff"] and "复核 U1 结算" in preview["diff"]
    assert preview["affected_units"] == ["U1"]


def test_old_lead_cannot_dispatch_queued_requirement(settings, monkeypatch):
    mid = "20261221-120200-kiro-1a2b3c"
    _create_main_task(settings, mid)
    row = dict(current_id=mid,state="running",units=[])
    monkeypatch.setattr(main_detail, "find", lambda *_: row)
    proposal = changes.append_requirement(mid, "新增日志", "记录业务操作", settings)
    changes.confirm_change(mid, proposal["id"], settings)
    row["current_id"] = "20261221-120202-kiro-2a2b3c"
    monkeypatch.setattr(hub, "continue_task", lambda *a, **kw: pytest.fail("旧主控尝试投递"))
    changes.deliver(settings, mid, mid)
    assert changes.list_changes(mid, settings)[0]["delivery"] == "queued"
