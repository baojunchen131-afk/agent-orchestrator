"""测试 tasks.query 和 tasks.ownership 模块。"""
import ast
import json
import time
from pathlib import Path

import pytest

from agent_hub import hub
from agent_hub.errors import HubError
from agent_hub.tasks import ownership, query, repository


@pytest.fixture
def temp_home(tmp_path):
    """创建临时 AGENT_HUB_HOME 目录。"""
    home = tmp_path / "hub"
    home.mkdir()
    tasks = home / "tasks"
    tasks.mkdir()
    return home


def create_task(tasks_dir: Path, task_id: str, meta: dict, result: dict | None = None) -> Path:
    """创建测试任务目录。"""
    task_dir = tasks_dir / task_id
    task_dir.mkdir()
    meta["id"] = task_id
    meta["created_at"] = meta.get("created_at", time.time())
    (task_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    if result:
        (task_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return task_dir


class TestQueryNoWrite:
    """查询操作不应写入文件。"""

    def test_get_no_write(self, temp_home):
        """get 不应修改任何文件。"""
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp"},
                   {"status": "succeeded", "finished_at": time.time()})

        # 记录所有文件的状态
        files_before = {}
        for f in tasks_dir.rglob("*"):
            if f.is_file():
                files_before[f] = (f.stat().st_size, f.stat().st_mtime)

        # 执行查询
        task_dir = tasks_dir / "20261222-120000-kiro-abc123"
        result = query.get("20261222-120000-kiro-abc123", task_dir, tasks_dir)

        assert result["status"] == "succeeded"

        # 验证文件未变化
        for f in tasks_dir.rglob("*"):
            if f.is_file():
                assert f in files_before, f"新文件: {f}"
                assert files_before[f] == (f.stat().st_size, f.stat().st_mtime), f"文件被修改: {f}"

        # 验证没有新文件
        assert len(list(tasks_dir.rglob("*"))) == len(files_before) + 1  # +1 for task dir

    def test_list_tasks_no_write(self, temp_home):
        """list_tasks 不应修改任何文件。"""
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp"},
                   {"status": "succeeded"})
        create_task(tasks_dir, "20261222-120001-codex-def456",
                   {"worker": "codex", "prompt": "test2", "cwd": "/tmp"},
                   {"status": "failed"})

        files_before = {f: (f.stat().st_size, f.stat().st_mtime)
                       for f in tasks_dir.rglob("*") if f.is_file()}

        result = query.list_tasks(tasks_dir)
        assert len(result) == 2

        for f in tasks_dir.rglob("*"):
            if f.is_file():
                assert files_before[f] == (f.stat().st_size, f.stat().st_mtime)

    def test_stats_no_write(self, temp_home):
        """stats 不应修改任何文件。"""
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp", "role": "lead"},
                   {"status": "succeeded", "finished_at": time.time()})

        files_before = {f: (f.stat().st_size, f.stat().st_mtime)
                       for f in temp_home.rglob("*") if f.is_file()}

        # stats 需要 settings，创建一个简单的 mock
        from agent_hub.config import Settings
        settings = Settings(
            home=temp_home,
            allowed_roots=[Path("/tmp")],
            kiro_workspace=temp_home,
        )

        result = query.stats(settings)
        assert result["days"] == 7

        for f in temp_home.rglob("*"):
            if f.is_file():
                assert files_before[f] == (f.stat().st_size, f.stat().st_mtime)


class TestOwnershipCheck:
    """测试任务归属检查。"""

    def test_check_owner_wrong_parent(self, temp_home):
        """非本主控子任务应被拒绝。"""
        tasks_dir = temp_home / "tasks"
        # 创建主控任务 - 使用有效格式的任务 ID
        create_task(tasks_dir, "20261222-120000-kiro-aaa111",
                   {"worker": "kiro", "prompt": "lead", "cwd": "/tmp", "role": "lead"},
                   {"status": "running"})
        # 创建另一个主控的子任务
        create_task(tasks_dir, "20261222-120001-kiro-bbb222",
                   {"worker": "kiro", "prompt": "child", "cwd": "/tmp", "parent_id": "20261222-120000-kiro-ccc333"},
                   {"status": "running"})

        with pytest.raises(HubError, match="主控只可查询自己的子任务"):
            ownership.check_owner("20261222-120001-kiro-bbb222", "20261222-120000-kiro-aaa111",
                                  tasks_dir / "20261222-120001-kiro-bbb222", tasks_dir)

    def test_handover_target_valid(self, temp_home):
        """移交后的任务归属应正确。"""
        tasks_dir = temp_home / "tasks"
        # 原主控 - 使用有效的十六进制后缀
        create_task(tasks_dir, "20261222-120000-kiro-aaa111",
                   {"worker": "kiro", "prompt": "lead", "cwd": "/tmp", "role": "lead"},
                   {"status": "lost"})
        # 新主控（续跑）
        create_task(tasks_dir, "20261222-120001-kiro-bbb222",
                   {"worker": "kiro", "prompt": "lead", "cwd": "/tmp", "role": "lead", "adopts": "20261222-120000-kiro-aaa111"},
                   {"status": "running"})
        # 子任务
        create_task(tasks_dir, "20261222-120002-dsh-ccc333",
                   {"worker": "dsh", "prompt": "child", "cwd": "/tmp", "parent_id": "20261222-120000-kiro-aaa111"},
                   {"status": "running"})

        # 创建 handover 文件
        handover_file = tasks_dir / "20261222-120000-kiro-aaa111" / ownership.HANDOVER
        handover_file.write_text("20261222-120001-kiro-bbb222")

        # 验证移交目标
        target = ownership.handover_target(tasks_dir / "20261222-120000-kiro-aaa111")
        assert target == "20261222-120001-kiro-bbb222"

        # 验证子任务归属
        child_meta = repository.read_meta(tasks_dir / "20261222-120002-dsh-ccc333")
        owner = ownership.child_owner(child_meta, tasks_dir)
        assert owner == "20261222-120001-kiro-bbb222"


class TestSessionMutex:
    """测试会话互斥。"""

    def test_same_session_blocked(self, temp_home):
        """同一会话不应允许并发。"""
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp", "kiro_session_id": "sess-1"},
                   {"status": "running"})
        (tasks_dir / "20261222-120000-kiro-abc123" / "runner.pid").write_text("12345")

        # 模拟 status 函数
        def mock_status(task_dir):
            if "abc123" in str(task_dir):
                return {"status": "running"}
            return {"status": "succeeded"}

        continue_info = {"session_id": "sess-1", "agent_root": None, "task_id": None}

        with pytest.raises(HubError, match="同一会话的任务"):
            ownership.check_session_free("kiro", continue_info, tasks_dir, mock_status)

    def test_different_session_allowed(self, temp_home):
        """不同会话应允许并发。"""
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp", "kiro_session_id": "sess-1"},
                   {"status": "running"})

        def mock_status(task_dir):
            return {"status": "running"}

        continue_info = {"session_id": "sess-2", "agent_root": None, "task_id": None}

        # 不应抛出异常
        ownership.check_session_free("kiro", continue_info, tasks_dir, mock_status)


class TestDependencyDirection:
    """测试模块依赖方向。"""

    def test_no_hub_import_in_tasks(self):
        """tasks 模块不应导入 hub、runner、server、web。"""
        forbidden = {"hub", "runner", "server", "web"}

        for module_path in (Path(__file__).resolve().parents[1] / "agent_hub/tasks").glob("*.py"):
            if module_path.name == "__init__.py":
                continue

            with open(module_path) as f:
                tree = ast.parse(f.read())

            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    # 检查 from agent_hub.hub 或 from .hub
                    for name in forbidden:
                        assert name not in module.split("."), \
                            f"{module_path} 导入了被禁止的模块: {module}"
                        for alias in node.names:
                            assert alias.name != name or module.startswith("agent_hub.tasks"), \
                                f"{module_path} 导入了被禁止的名字: {alias.name}"
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        for name in forbidden:
                            assert name not in alias.name.split("."), \
                                f"{module_path} 导入了被禁止的模块: {alias.name}"

    def test_no_hub_import_in_errors(self):
        """errors 模块不应导入 hub。"""
        with open(Path(__file__).resolve().parents[1] / "agent_hub/errors.py") as f:
            tree = ast.parse(f.read())

        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", "") or ""
                for alias in getattr(node, "names", []):
                    module = module or alias.name
                assert "hub" not in module, f"errors.py 导入了 hub: {module}"


class TestHubQueryCompatibility:
    """测试 hub.py 与 query.py 返回值一致。"""

    def test_get_compatibility(self, temp_home):
        """hub.get 和 query.get 应返回相同结果。"""
        from agent_hub.config import Settings
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp", "role": "lead"},
                   {"status": "succeeded", "finished_at": time.time()})

        settings = Settings(
            home=temp_home,
            allowed_roots=[Path("/tmp")],
            kiro_workspace=temp_home,
        )

        hub_result = hub.get("20261222-120000-kiro-abc123", settings)
        query_result = query.get("20261222-120000-kiro-abc123",
                                  tasks_dir / "20261222-120000-kiro-abc123", tasks_dir)

        # 比较关键字段
        assert hub_result["task_id"] == query_result["task_id"]
        assert hub_result["worker"] == query_result["worker"]
        assert hub_result["status"] == query_result["status"]
        assert hub_result["cwd"] == query_result["cwd"]

    def test_list_tasks_compatibility(self, temp_home):
        """hub.list_tasks 和 query.list_tasks 应返回相同结果。"""
        from agent_hub.config import Settings
        tasks_dir = temp_home / "tasks"
        create_task(tasks_dir, "20261222-120000-kiro-abc123",
                   {"worker": "kiro", "prompt": "test", "cwd": "/tmp"},
                   {"status": "succeeded"})

        settings = Settings(
            home=temp_home,
            allowed_roots=[Path("/tmp")],
            kiro_workspace=temp_home,
        )

        hub_result = hub.list_tasks(settings)
        query_result = query.list_tasks(tasks_dir)

        assert len(hub_result) == len(query_result)
        if hub_result:
            assert hub_result[0]["task_id"] == query_result[0]["task_id"]
