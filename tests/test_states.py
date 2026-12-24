"""D1：三层状态的常量与各模块实际使用的取值一致，文档列出每一个取值；result.json 只写终态。"""
import json
from pathlib import Path

import pytest

from agent_hub import lifecycle, main_tasks
from agent_hub.tasks import repository, states

DOC = Path(__file__).resolve().parents[1] / "docs" / "plan2-states.md"


def test_constants_match_modules():
    assert states.EXECUTION_STATES == repository.STATUSES
    assert set(states.WRITABLE_STATES) | set(states.INFERRED_STATES) == set(states.EXECUTION_STATES)
    assert set(lifecycle.DELIVERY_STATES) <= set(states.DELIVERY_STATES)
    assert set(states.DELIVERY_STATES) - set(lifecycle.DELIVERY_STATES) <= set(states.EXECUTION_STATES)
    assert states.MAIN_STATES == main_tasks._STATES


def test_document_lists_every_state():
    text = DOC.read_text(encoding="utf-8")
    for value in {*states.EXECUTION_STATES, *states.UNIT_STATES, *states.DELIVERY_STATES, *states.MAIN_STATES}:
        assert f"`{value}`" in text, value


@pytest.mark.parametrize("status", ["running", "lost", "done", None, 3])
def test_write_result_rejects_non_terminal(tmp_path, status):
    folder = tmp_path / "20261224-120000-dsh-aaaaaa"
    folder.mkdir()
    with pytest.raises(repository.RepositoryError, match="只能是"):
        repository.write_result(folder, {"status": status})
    assert not (folder / "result.json").exists()


@pytest.mark.parametrize("status", states.WRITABLE_STATES)
def test_write_result_accepts_terminal(tmp_path, status):
    folder = tmp_path / "20261224-120000-dsh-aaaaaa"
    folder.mkdir()
    repository.write_result(folder, {"status": status})
    assert json.loads((folder / "result.json").read_text())["status"] == status
