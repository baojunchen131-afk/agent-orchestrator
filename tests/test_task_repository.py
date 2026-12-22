"""任务仓库专项测试：覆盖 A2 迁移的兼容性。

测试范围：
- 路径校验与越界符号链接
- 元数据读写（严格/容错模式）
- 结果读取
- 任务枚举
- PID 可替换与失联处理
- 状态计算（30 秒启动宽限）
"""
import json
import os
import time

import pytest

from agent_hub.tasks.repository import (
    RepositoryError,
    compute_status,
    create_task_dir,
    list_task_dirs,
    read_meta,
    read_result,
    task_path,
    validate_task_id,
    write_meta,
    write_result,
)


class TestTaskIdValidation:
    """任务 ID 格式校验。"""

    def test_valid_task_id(self):
        """合法 ID 不抛异常。"""
        validate_task_id("20261222-123456-kiro-abc123")
        validate_task_id("20260101-000000-codex-000000")

    @pytest.mark.parametrize("bad_id", [
        "invalid",
        "20261222-123456-INVALID-abc123",  # worker 含大写
        "20261222-123456-kiro-ABC123",  # 随机含大写
        "20261222-123456-kiro-abc12",  # 随机太短
        "20261222-123456-kiro-abc1234",  # 随机太长
        "20261222-12345-kiro-abc123",  # 时间太短
        "2026122-123456-kiro-abc123",  # 日期太短
        "",
        "../../etc/passwd",
    ])
    def test_invalid_task_id(self, bad_id):
        """非法 ID 抛 RepositoryError。"""
        with pytest.raises(RepositoryError, match="非法的 task_id"):
            validate_task_id(bad_id)


class TestTaskPath:
    """任务路径获取。"""

    def test_task_path_valid(self, tmp_path):
        """存在任务的目录返回正确路径。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        result = task_path("20261222-123456-kiro-abc123", tmp_path)
        assert result == task_dir

    def test_task_path_not_found(self, tmp_path):
        """不存在的任务抛异常。"""
        with pytest.raises(RepositoryError, match="任务不存在"):
            task_path("20261222-123456-kiro-abc123", tmp_path)

    def test_task_path_symlink_escape(self, tmp_path):
        """越界符号链接被拒绝。"""
        # 创建外部目录
        outside = tmp_path.parent / "outside"
        outside.mkdir(exist_ok=True)

        # 创建任务目录并替换为指向外部的符号链接
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        task_dir.rmdir()
        task_dir.symlink_to(outside)

        with pytest.raises(RepositoryError, match="符号链接越界"):
            task_path("20261222-123456-kiro-abc123", tmp_path)

    def test_task_path_symlink_inside(self, tmp_path):
        target = tmp_path / "other"
        target.mkdir()
        tid = "20261222-123456-kiro-abc123"
        (tmp_path / tid).symlink_to(target)
        with pytest.raises(RepositoryError):
            task_path(tid, tmp_path)


class TestEnsureTaskDir:
    """任务目录创建。"""

    def test_ensure_creates_dir(self, tmp_path):
        """创建不存在的目录。"""
        result = create_task_dir("20261222-123456-kiro-abc123", tmp_path)
        assert result.is_dir()
        assert result.name == "20261222-123456-kiro-abc123"

    def test_ensure_existing_dir(self, tmp_path):
        tid = "20261222-123456-kiro-abc123"
        create_task_dir(tid, tmp_path)
        with pytest.raises(FileExistsError):
            create_task_dir(tid, tmp_path)


class TestMetaReadWrite:
    """元数据读写。"""

    def test_write_and_read_meta(self, tmp_path):
        """写入后读取一致。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        meta = {"worker": "kiro", "prompt": "测试任务", "cwd": "/tmp"}
        write_meta(task_dir, meta)

        result = read_meta(task_dir)
        assert result == meta

    def test_read_meta_strict_missing(self, tmp_path):
        """严格模式下缺失文件抛异常。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        with pytest.raises(FileNotFoundError):
            read_meta(task_dir, strict=True)

    def test_read_meta_non_strict_missing(self, tmp_path):
        """容错模式下缺失文件返回空字典。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        result = read_meta(task_dir, strict=False)
        assert result == {}

    def test_read_meta_strict_invalid_json(self, tmp_path):
        """严格模式下无效 JSON 抛异常。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        (task_dir / "meta.json").write_text("not json")
        with pytest.raises(json.JSONDecodeError):
            read_meta(task_dir, strict=True)

    def test_read_meta_non_strict_invalid_json(self, tmp_path):
        """容错模式下无效 JSON 返回空字典。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        (task_dir / "meta.json").write_text("not json")
        result = read_meta(task_dir, strict=False)
        assert result == {}

    def test_meta_utf8(self, tmp_path):
        """元数据支持中文。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        meta = {"prompt": "你好世界", "描述": "测试中文"}
        write_meta(task_dir, meta)
        result = read_meta(task_dir)
        assert result["prompt"] == "你好世界"


class TestResultReadWrite:
    """结果读写。"""

    def test_write_and_read_result(self, tmp_path):
        """写入后读取一致。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        result = {"status": "succeeded", "exit_code": 0, "duration_s": 1.5}
        write_result(task_dir, result)

        data = read_result(task_dir)
        assert data == result

    def test_read_result_missing(self, tmp_path):
        """缺失 result.json 返回空字典。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        data = read_result(task_dir, strict=False)
        assert data == {}

    def test_read_result_strict_invalid_json(self, tmp_path):
        """严格模式下无效 JSON 抛异常。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        (task_dir / "result.json").write_text("not json")
        with pytest.raises(json.JSONDecodeError):
            read_result(task_dir, strict=True)

    def test_read_result_non_strict_invalid_json(self, tmp_path):
        """容错模式下无效 JSON 返回空字典。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        (task_dir / "result.json").write_text("not json")
        data = read_result(task_dir, strict=False)
        assert data == {}


class TestListTaskDirs:
    """任务目录枚举。"""

    def test_list_empty(self, tmp_path):
        """空目录返回空列表。"""
        assert list_task_dirs(tmp_path) == []

    def test_list_single(self, tmp_path):
        """单个任务正确返回。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        result = list_task_dirs(tmp_path)
        assert len(result) == 1
        assert result[0] == task_dir

    def test_list_multiple_sorted(self, tmp_path):
        """多个任务按时间倒序。"""
        # 创建多个任务目录（名称按时间排序）
        for name in ["20261220-120000-kiro-aaa111", "20261221-120000-kiro-bbb222", "20261222-120000-kiro-ccc333"]:
            (tmp_path / name).mkdir()

        result = list_task_dirs(tmp_path)
        assert len(result) == 3
        # 默认 reverse=True，最新的在前
        assert result[0].name == "20261222-120000-kiro-ccc333"
        assert result[2].name == "20261220-120000-kiro-aaa111"

    def test_list_forward_order(self, tmp_path):
        """正向排序。"""
        for name in ["20261220-120000-kiro-aaa111", "20261222-120000-kiro-ccc333"]:
            (tmp_path / name).mkdir()

        result = list_task_dirs(tmp_path, reverse=False)
        assert result[0].name == "20261220-120000-kiro-aaa111"

    def test_list_ignores_non_task_dirs(self, tmp_path):
        """忽略非任务格式的目录。"""
        (tmp_path / "20261222-123456-kiro-abc123").mkdir()
        (tmp_path / ".lock").mkdir()  # 不符合格式
        (tmp_path / "random_dir").mkdir()  # 不符合格式

        result = list_task_dirs(tmp_path)
        assert len(result) == 1
        assert result[0].name == "20261222-123456-kiro-abc123"


class TestComputeStatus:
    """状态计算。"""

    def test_status_from_result(self, tmp_path):
        """有有效 result.json 时返回其状态。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        write_result(task_dir, {"status": "succeeded", "exit_code": 0})

        result = compute_status(task_dir)
        assert result["status"] == "succeeded"

    def test_status_running_with_pid(self, tmp_path):
        """无 result 但有存活 PID 时为 running。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        # 写一个当前进程的 PID
        (task_dir / "runner.pid").write_text(str(os.getpid()))

        result = compute_status(task_dir)
        assert result["status"] == "running"

    def test_status_running_grace_period(self, tmp_path):
        """无 PID 但在启动宽限期内为 running。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        # 不写 PID 文件，目录刚创建

        result = compute_status(task_dir)
        assert result["status"] == "running"

    def test_status_lost_after_grace(self, tmp_path):
        """无 PID 且超过宽限期为 lost。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        # 修改 mtime 为很久以前
        old_time = time.time() - 60  # 60 秒前
        os.utime(task_dir, (old_time, old_time))

        result = compute_status(task_dir)
        assert result["status"] == "lost"

    def test_status_lost_dead_pid(self, tmp_path):
        """PID 文件存在但进程已死为 lost。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        # 写一个不存在的 PID
        (task_dir / "runner.pid").write_text("99999999")

        result = compute_status(task_dir)
        assert result["status"] == "lost"
        assert "error" in result

    def test_status_invalid_result_json(self, tmp_path):
        """result.json 无效时回退到 PID 检查。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        task_dir.mkdir()
        (task_dir / "result.json").write_text("not json")
        (task_dir / "runner.pid").write_text(str(os.getpid()))

        result = compute_status(task_dir)
        assert result["status"] == "running"

    def test_status_missing_task_dir(self, tmp_path):
        """任务目录不存在时为 lost。"""
        task_dir = tmp_path / "20261222-123456-kiro-abc123"
        # 不创建目录

        result = compute_status(task_dir)
        assert result["status"] == "lost"
        assert "missing" in result


@pytest.mark.parametrize("alive", [True, False])
def test_status_probe_preserves_decisions_and_resumes(tmp_path, alive):
    pid = tmp_path / "runner.pid"
    pid.write_text("123")
    (tmp_path / "live-decisions.json").write_text('[{"id":"question"}]')
    (tmp_path / "resumes.json").write_text("[1]")
    calls = []
    result = compute_status(tmp_path, probe=lambda path: calls.append(path) or alive)
    assert calls == [pid]
    assert result["status"] == ("running" if alive else "lost")
    assert result["needs_human"] and result["hub_issues"] == [{"id": "question"}]
    assert result["resumes"] == [1]
    (tmp_path / "cancel_requested").touch()
    assert "needs_human" not in compute_status(tmp_path, probe=lambda _: alive)
    write_result(tmp_path, {"status": "failed"})
    assert compute_status(tmp_path, probe=lambda _: pytest.fail("已有结果")) == {"status": "failed"}


@pytest.mark.parametrize("raw", [b"null", b"[]", b"\xff", b"{"])
def test_non_object_records_are_not_metadata(tmp_path, raw):
    (tmp_path / "meta.json").write_bytes(raw)
    assert read_meta(tmp_path, strict=False) == {}
    with pytest.raises(ValueError):
        read_meta(tmp_path)


@pytest.mark.parametrize("raw", ["0", "-1", "not-a-pid"])
def test_invalid_pid_does_not_probe_process_groups(tmp_path, monkeypatch, raw):
    (tmp_path / "runner.pid").write_text(raw)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("不得探测进程组"))
    assert compute_status(tmp_path)["status"] == "lost"
