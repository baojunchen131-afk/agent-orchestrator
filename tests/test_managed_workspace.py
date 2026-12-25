"""Plan3 B1：千机工作根目录配置、派发目标校验与权限预检。"""
import pytest

from agent_hub import config
from agent_hub.errors import InvalidRequest
from agent_hub.execution import preflight
from agent_hub.orchestration import dispatch
from agent_hub.workspace import managed


@pytest.fixture
def env(tmp_path, monkeypatch):
    work, pilot = tmp_path / "workspace", tmp_path / "agentpilot"
    work.mkdir()
    for kind in managed.KINDS:
        (pilot / kind).mkdir(parents=True)
    for k, v in {"AGENT_HUB_HOME": tmp_path / "home", "AGENT_HUB_ENV_FILE": tmp_path / "none",
                 "AGENT_HUB_ALLOWED_ROOTS": work}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv("AGENT_HUB_AGENTPILOT_ROOT", raising=False)
    return work.resolve(), pilot.resolve()


def test_unset_root_keeps_old_behaviour(env):
    work, pilot = env
    s = config.load_settings()
    assert s.agentpilot_root is None and managed.writable_roots(s) == []
    with pytest.raises(InvalidRequest, match="不在允许的范围内"):
        dispatch.resolve_cwd(str(pilot / "development"), s)


def test_configured_root_allows_managed_dirs_but_not_archive(env):
    work, pilot = env
    config.save_config({"agentpilot_root": str(pilot)})
    s = config.load_settings()
    assert s.agentpilot_root == pilot
    (pilot / "review" / "r1").mkdir()
    assert dispatch.resolve_cwd(str(pilot / "review" / "r1"), s) == pilot / "review" / "r1"
    (pilot / "archive" / "old").mkdir()
    with pytest.raises(InvalidRequest, match="归档只读"):
        dispatch.resolve_cwd(str(pilot / "archive" / "old"), s)
    with pytest.raises(InvalidRequest):
        dispatch.resolve_cwd(str(pilot), s)  # 根目录本身不是派发目标
    assert managed.kind_of(s, pilot / "temp" / "x") == "temp" and managed.kind_of(s, work) is None
    r = preflight.check(s, pilot / "review" / "r1", [str(pilot / "archive" / "old")])
    assert r["missing"] and any("归档" in c["detail"] for c in r["checks"] if not c["ok"])
    config.save_config({"agentpilot_root": ""})
    assert config.load_settings().agentpilot_root is None


@pytest.mark.parametrize("bad, message", [("home", "范围过大"), ("overlap", "重叠"), ("inside", "重叠"), ("missing", "不存在")])
def test_invalid_roots_rejected(env, tmp_path, bad, message):
    from pathlib import Path
    work, pilot = env
    value = {"home": str(Path.home()), "overlap": str(work), "inside": str(work / "sub"), "missing": str(tmp_path / "nope")}[bad]
    if bad == "inside":
        (work / "sub").mkdir()
    with pytest.raises(config.ConfigError, match=message):
        config.save_config({"agentpilot_root": value})


def test_managed_target_writable_with_allowed_scope(env):
    """第二轮审查 minor：kiro_write_scope=allowed 时，管理目录中的目标自身可写，其余管理目录仍不可写。"""
    work, pilot = env
    config.save_config({"agentpilot_root": str(pilot), "kiro_write_scope": "allowed"})
    s = config.load_settings()
    (pilot / "development" / "d1").mkdir()
    r = preflight.check(s, pilot / "development" / "d1", [str(pilot / "development" / "d1" / "x"), str(pilot / "review")])
    assert r["missing"] == [str(pilot / "review")]


def test_kind_root_and_archived_workspace_rejected(env):
    import json
    work, pilot = env
    config.save_config({"agentpilot_root": str(pilot)})
    s = config.load_settings()
    with pytest.raises(InvalidRequest, match="整个用途目录"):
        dispatch.resolve_cwd(str(pilot / "development"), s)
    (pilot / "review" / "w1").mkdir()
    (s.home / "workspaces.json").write_text(json.dumps({"items": {"w": {"path": str(pilot / "review" / "w1"), "state": "archived"}}}))
    with pytest.raises(InvalidRequest, match="已归档"):
        dispatch.resolve_cwd(str(pilot / "review" / "w1"), s)
