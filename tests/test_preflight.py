"""Plan3 A3：权限预检的规则与 launch 的实际可写范围一致；符号链接和 .. 不能越界。"""
import os
from types import SimpleNamespace

from agent_hub.execution import preflight


def settings(tmp_path, scope="target", **kw):
    work = tmp_path / "work"
    return SimpleNamespace(allowed_roots=[work.resolve()], kiro_write_scope=scope, read_only_roots=[],
                           kiro_sandbox=False, **kw)


def test_target_scope_only_allows_project(tmp_path):
    proj = tmp_path / "work" / "proj"
    proj.mkdir(parents=True)
    s = settings(tmp_path)
    r = preflight.check(s, proj, [str(proj / "a"), str(tmp_path / "work" / "other")])
    assert not r["ok"] and r["missing"] == [str(tmp_path / "work" / "other")]
    assert preflight.check(settings(tmp_path, "allowed"), proj, [str(tmp_path / "work" / "other")])["ok"]


def test_outside_protected_readonly_and_symlink_escape(tmp_path):
    proj = tmp_path / "work" / "proj"
    proj.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, tmp_path / "work" / "link")
    ro = tmp_path / "work" / "ro"
    ro.mkdir()
    s = settings(tmp_path, "allowed")
    s.read_only_roots = [ro.resolve()]
    r = preflight.check(s, proj, [str(tmp_path / "work" / "link" / "x"), str(ro), str(tmp_path / "work" / "p" / ".." / ".." / "outside"),
                                  str(tmp_path / "work" / "guard")], protected=[(tmp_path / "work" / "guard").resolve()])
    reasons = {c["name"]: c["detail"] for c in r["checks"] if not c["ok"]}
    assert len(r["missing"]) == 4, reasons
    assert any("只读" in d for d in reasons.values()) and any("受保护" in d for d in reasons.values())


def test_missing_project_and_relative_path(tmp_path):
    s = settings(tmp_path)
    r = preflight.check(s, tmp_path / "work" / "nope", ["relative/path"])
    assert not r["ok"] and "relative/path" in r["missing"]


def test_fingerprint_changes_with_scope(tmp_path):
    assert preflight.fingerprint(settings(tmp_path)) != preflight.fingerprint(settings(tmp_path, "allowed"))


def test_filesystem_permission_checked(tmp_path):
    proj = tmp_path / "work" / "proj"
    locked = tmp_path / "work" / "locked"
    proj.mkdir(parents=True)
    locked.mkdir()
    locked.chmod(0o500)
    try:
        r = preflight.check(settings(tmp_path, "allowed"), proj, [str(locked / "x")])
        assert not r["ok"] and any("文件系统权限" in c["detail"] for c in r["checks"])
    finally:
        locked.chmod(0o700)
