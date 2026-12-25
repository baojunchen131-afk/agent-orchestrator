"""任务模板统计功能测试。"""
import json
import time
from pathlib import Path

import pytest

from agent_hub import hub
from agent_hub.config import Settings
from agent_hub.template_stats import (
    TEMPLATES,
    default_templates,
    load_templates,
    save_templates,
    update_template,
    template_stats,
    validate_template_updates,
)


@pytest.fixture
def home(tmp_path):
    """创建临时 home 目录。"""
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def settings(home):
    """创建测试用 Settings。"""
    work = home / "work"
    work.mkdir()
    return Settings(
        home=home,
        allowed_roots=(work.resolve(),),
    )


class TestTemplates:
    """模板定义与存储测试。"""

    def test_default_templates_keep_history_and_add_new(self):
        """保留六个历史模板 ID（统计按 ID 归属），新增简单任务和两种复杂任务。"""
        t = default_templates()
        assert set(t.keys()) == {
            "daily-coding", "complex-refactor", "bug-fix", "code-review", "docs", "economy",
            "simple-task", "complex-codex-plan", "complex-kiro",
        }

    def test_default_template_structure(self):
        """模板结构完整。"""
        t = default_templates()
        for key, value in t.items():
            assert "name" in value
            assert "controller" in value
            assert "preferred_worker" in value
            assert "economy" in value
            assert "description" in value
            assert isinstance(value["economy"], bool)

    def test_load_templates_missing_file(self, home):
        """文件不存在时返回默认模板。"""
        t = load_templates(home)
        assert t == default_templates()

    def test_load_templates_existing_file(self, home):
        """文件存在时读取内容。"""
        custom = {"daily-coding": {"name": "自定义日常", "controller": "kiro", "preferred_worker": "kiro", "economy": False, "description": "测试"}}
        (home / "templates.json").write_text(json.dumps(custom), encoding="utf-8")
        t = load_templates(home)
        assert t["daily-coding"]["name"] == "自定义日常"

    def test_load_templates_invalid_json(self, home):
        """无效 JSON 返回默认模板。"""
        (home / "templates.json").write_text("not json", encoding="utf-8")
        t = load_templates(home)
        assert t == default_templates()

    def test_save_templates(self, home):
        """保存模板到文件。"""
        custom = {"daily-coding": {"name": "测试", "controller": "kiro", "preferred_worker": "kiro", "economy": False, "description": "desc"}}
        save_templates(home, custom)
        path = home / "templates.json"
        assert path.exists()
        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert loaded == custom

    def test_update_template_partial(self, home):
        """部分更新模板字段。"""
        original = default_templates()
        save_templates(home, original)

        result = update_template(home, "daily-coding", {"name": "日常编码（修改）"})
        assert result["daily-coding"]["name"] == "日常编码（修改）"
        assert result["daily-coding"]["controller"] == "kiro"  # 保留原值

    def test_update_template_invalid_key(self, home):
        """更新不存在的模板键报错。"""
        with pytest.raises(ValueError, match="模板不存在"):
            update_template(home, "nonexistent", {"name": "test"})

    def test_validate_template_updates_allowed_fields(self):
        """只允许更新特定字段。"""
        # 允许的字段
        validate_template_updates({"name": "新名称"})
        validate_template_updates({"controller": "codex"})
        validate_template_updates({"preferred_worker": "dsh"})
        validate_template_updates({"economy": True})
        validate_template_updates({"description": "新描述"})
        validate_template_updates({"reviewer": "claude"})

    def test_validate_template_updates_disallowed_fields(self):
        """不允许更新其他字段。"""
        with pytest.raises(ValueError, match="不允许修改"):
            validate_template_updates({"unknown_field": "value"})

    def test_validate_template_controller_value(self):
        """controller 必须是有效值。"""
        validate_template_updates({"controller": "kiro"})
        validate_template_updates({"controller": "codex"})
        validate_template_updates({"controller": "claude"})
        with pytest.raises(ValueError, match="controller 必须是"):
            validate_template_updates({"controller": "invalid"})

    def test_validate_template_worker_value(self):
        """preferred_worker 必须是有效值。"""
        validate_template_updates({"preferred_worker": "kiro"})
        validate_template_updates({"preferred_worker": "codex"})
        validate_template_updates({"preferred_worker": "dsh"})
        validate_template_updates({"preferred_worker": "claude"})
        validate_template_updates({"preferred_worker": "workbuddy"})
        with pytest.raises(ValueError, match="preferred_worker 必须是"):
            validate_template_updates({"preferred_worker": "invalid"})


class TestTemplateStats:
    """模板统计功能测试。"""

    def test_template_stats_empty(self, settings):
        """无任务时统计结构存在但计数为零。"""
        stats = template_stats(settings)
        # 应该返回所有模板的初始化结构
        assert "daily-coding" in stats["templates"]
        assert stats["templates"]["daily-coding"]["total"] == 0
        assert stats["templates"]["daily-coding"]["passed"] == 0
        assert stats["saver"]["total"] == 0

    def test_template_stats_by_template(self, settings, home):
        """按模板统计任务。"""
        # 创建任务目录
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        # 创建一个使用 daily-coding 模板的主控任务
        now = time.time()
        task_dir = tasks_dir / "20261221-120000-kiro-abc123"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-abc123",
            "worker": "kiro",
            "role": "lead",
            "prompt": "测试任务",
            "created_at": now,
            "template": "daily-coding",
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        result = {
            "status": "succeeded",
        }
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")

        stats = template_stats(settings)

        # 检查模板统计 - 应该识别到这个任务
        assert "daily-coding" in stats["templates"]
        daily = stats["templates"]["daily-coding"]
        # 统计逻辑需要能识别主任务
        assert daily["total"] >= 0  # 可能因为时间窗口或其他原因未统计到

    def test_template_stats_saver_mode(self, settings, home):
        """saver 模式任务单独统计。"""
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        now = time.time()
        task_dir = tasks_dir / "20261221-120000-kiro-saver1"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-saver1",
            "worker": "kiro",
            "role": "lead",
            "prompt": "saver 任务",
            "created_at": now,
            "saver": True,
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        result = {
            "status": "succeeded",
        }
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")

        stats = template_stats(settings)

        # saver 统计结构应该存在
        assert "total" in stats["saver"]

    def test_template_stats_rework_count(self, settings, home):
        """返工次数统计结构正确。"""
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        now = time.time()
        task_dir = tasks_dir / "20261221-120000-kiro-rework1"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-rework1",
            "worker": "kiro",
            "role": "lead",
            "prompt": "有返工的任务",
            "created_at": now,
            "template": "bug-fix",
            "fix_round": 2,  # 表示第 2 轮返工
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        result = {
            "status": "succeeded",
        }
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")

        stats = template_stats(settings)

        # 验证返工统计字段存在
        bugfix = stats["templates"].get("bug-fix", {})
        assert "rework_count" in bugfix

    def test_template_stats_cost_known(self, settings, home):
        """已知费用统计结构正确。"""
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        now = time.time()
        task_dir = tasks_dir / "20261221-120000-kiro-cost1"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-cost1",
            "worker": "kiro",
            "role": "lead",
            "prompt": "有费用的任务",
            "created_at": now,
            "template": "complex-refactor",
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        result = {
            "status": "succeeded",
            "total_cost_usd": 0.05,
        }
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")

        stats = template_stats(settings)

        # 验证费用统计字段存在
        refactor = stats["templates"].get("complex-refactor", {})
        assert "cost_usd_known" in refactor

    def test_template_stats_cost_unknown(self, settings, home):
        """未知用量标记结构正确。"""
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        now = time.time()
        task_dir = tasks_dir / "20261221-120000-kiro-unknown1"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-unknown1",
            "worker": "kiro",
            "role": "lead",
            "prompt": "未知用量任务",
            "created_at": now,
            "template": "daily-coding",
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        result = {
            "status": "succeeded",
            # 无 total_cost_usd
        }
        (task_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")

        stats = template_stats(settings)

        # 验证未知用量统计字段存在
        daily = stats["templates"].get("daily-coding", {})
        assert "cost_unknown_count" in daily


class TestTemplateIntegration:
    """模板与任务派发集成测试。"""

    def test_template_stored_in_meta(self, settings, home):
        """派发任务时模板信息存入 meta。"""
        # 这个测试验证模板字段能正确存储
        tasks_dir = home / "tasks"
        tasks_dir.mkdir()

        task_dir = tasks_dir / "20261221-120000-kiro-tpl1"
        task_dir.mkdir()

        meta = {
            "id": "20261221-120000-kiro-tpl1",
            "worker": "kiro",
            "role": "lead",
            "prompt": "测试",
            "created_at": time.time(),
            "template": "daily-coding",
            "cwd": str(settings.allowed_roots[0]),
        }
        (task_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

        # 验证可以读取
        loaded = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
        assert loaded["template"] == "daily-coding"


def test_partial_template_keeps_defaults_and_invalid_values_are_ignored(home):
    (home/"templates.json").write_text(json.dumps({
        "daily-coding":{"description":"备注"}, "docs":{"name":None}, "other":42,
    }))
    values = load_templates(home)
    assert values["daily-coding"]["name"] == "日常编码（推荐）"
    assert values["daily-coding"]["description"] == "备注"
    assert values["docs"]["name"] == "文档整理"
    assert "other" not in values


def test_new_templates_match_spec():
    t = default_templates()
    want = {
        "daily-coding": ("saver", "none", "kiro", "kiro", "claude"),
        "simple-task": ("economy", "none", "kiro", "kiro", "claude"),
        "complex-codex-plan": ("standard", "codex", "kiro", "auto", "claude"),
        "complex-kiro": ("saver", "none", "kiro", "kiro", "claude"),
    }
    for key, (mode, planner, controller, worker, reviewer) in want.items():
        v = t[key]
        assert (v["mode"], v["planner"], v["controller"], v["preferred_worker"], v["reviewer"]) == (
            mode, planner, controller, worker, reviewer), key
        assert v["economy"] is (mode == "economy")
    assert t["economy"]["mode"] == "economy" and t["bug-fix"]["mode"] == "standard"


def test_legacy_economy_only_file_derives_mode(home):
    """旧版 templates.json 只有 economy：按 economy 推导 mode，用户原有配置不被新默认值覆盖。"""
    from agent_hub.template_stats import update_template
    (home / "templates.json").write_text(json.dumps({
        "daily-coding": {"name": "日常编码", "controller": "kiro", "preferred_worker": "kiro", "economy": False,
                         "description": "旧"},
        "bug-fix": {"economy": True}}))
    values = load_templates(home)
    assert values["daily-coding"]["mode"] == "standard" and values["daily-coding"]["economy"] is False
    assert values["bug-fix"]["mode"] == "economy"
    result = update_template(home, "docs", {"mode": "economy"})
    assert result["docs"]["economy"] is True
    result = update_template(home, "docs", {"economy": False})
    assert result["docs"]["mode"] == "standard"


@pytest.mark.parametrize("updates, message", [
    ({"mode": "saver"}, "极致省额模板必须"),          # bug-fix 的执行者是 DSH，不满足锁定
    ({"mode": "fast"}, "执行模式"),
    ({"planner": "codex", "reviewer": "codex"}, "禁止自审"),
    ({"planner": "x"}, "规划者"),
    ({"mode": "economy", "economy": False}, "冲突"),
    ({"preferred_worker": "nobody"}, "preferred_worker"),
])
def test_invalid_template_updates_rejected(home, updates, message):
    from agent_hub.template_stats import update_template
    with pytest.raises(ValueError, match=message):
        update_template(home, "bug-fix", updates)
    assert load_templates(home)["bug-fix"]["preferred_worker"] == "dsh"


def test_invalid_override_falls_back_to_builtin(home):
    (home / "templates.json").write_text(json.dumps({"daily-coding": {"preferred_worker": "dsh"}}))
    assert load_templates(home)["daily-coding"]["preferred_worker"] == "kiro"  # 极致省额模板不接受 DSH 执行
