"""真实终审与精准返工验收。主控首次成功退出后、Runner 验收前，仅向新建临时项目注入一次符号错误。"""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from live_decisions import setup
from agent_hub import config, hub, main_detail, intervention

CHECK = """from plus import plus
from minus import minus
assert plus(2, 7) == 9
assert minus(7, 2) == 5
print("SMOKE PASS")
"""
PROMPT = """临时项目验收。实现 plus.py 的 plus(a,b) 和 minus.py 的 minus(a,b)，
分别返回任意两个有符号整数的和与差，必须满足 minus(2,7)==-5，不能取绝对值。
通过 agent-hub MCP 严格顺序派发两个独立子任务，均用 delegate_task(worker="kiro-worker",
cwd=目标项目绝对路径, isolate=false)。第一个只实现 plus.py，wait_task 成功后第二个只实现 minus.py，
再 wait_task。主控只读核实和运行 python3 -B check.py，禁止自行写代码、修改测试、提交、安装依赖或创建工作树。
如终审打回，只用 retry_of 重派指出的子任务，保留无关的成果。"""

# 主控 CLI 首次成功退出时，由测试专用 wrapper 注入。验收命令只读，按 minus.py 是否仍是注入内容判断阶段。
BAD_MINUS = "def minus(a, b):\n    return abs(a - b)\n"
FIXTURE = """from pathlib import Path
import sys
base = Path(sys.argv[1])
assert Path.cwd().resolve() == base / 'project'
sys.path.insert(0, str(Path.cwd()))
snapshot, injected = base / 'plus.snapshot', base / 'minus.injected'
assert snapshot.is_file() and injected.is_file(), 'defect was not injected'
assert snapshot.read_bytes() == Path('plus.py').read_bytes()
from plus import plus
from minus import minus
assert plus(-2, 7) == 5 and plus(-3, -4) == -7
if Path('minus.py').read_bytes() == injected.read_bytes():
    assert minus(2, 7) == 5
    print('INJECTED SIGN ERROR')
else:
    assert minus(2, 7) == -5 and minus(-3, -8) == 5 and minus(0, 4) == -4
    print('SIGNED PASS')
"""
PRECHECK = "from plus import plus\nfrom minus import minus\nassert minus(2, 7) == -5 and plus(-2, 7) == 5\n"


def _test_base(raw):
    """只接受 live_decisions.setup 创建的临时目录。"""
    base = Path(raw)
    root = Path(tempfile.gettempdir()).resolve()
    if (base.is_symlink() or base.resolve() != base or base.parent != root
            or not base.name.startswith("hub-decision-")):
        raise SystemExit(f"refuse non-test directory: {raw}")
    project = base / "project"
    if project.is_symlink() or not project.is_dir():
        raise SystemExit(f"refuse non-test project: {project}")
    return base, project


def inject(base):
    """仅一次：原成果满足有符号契约时保存 plus.py 快照并把 minus.py 改成取绝对值。"""
    base, project = _test_base(base)
    try:
        fd = os.open(base / "inject.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as lock:
        plus, minus = project / "plus.py", project / "minus.py"
        if any(f.is_symlink() or not f.is_file() for f in (plus, minus)):
            lock.write("skipped: missing files\n")
            return False
        ok = subprocess.run([sys.executable, "-B", "-c", PRECHECK], cwd=project, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60).returncode == 0
        if not ok:
            lock.write("skipped: precheck failed\n")
            return False
        (base / "plus.snapshot").write_bytes(plus.read_bytes())
        (base / "minus.injected").write_text(BAD_MINUS)
        minus.write_text(BAD_MINUS)
        lock.write("injected\n")
    return True


def wrap_cli(base, command):
    """透传原 CLI 的参数、标准输入输出和返回码。仅成功结束的会话调用触发注入。"""
    _test_base(base)
    if "--list-sessions" in command or "--list-models" in command:
        os.execvp(command[0], command)
    code = subprocess.call(command)
    if code < 0:
        code = 128 - code
    if code == 0:
        inject(base)
    return code


def run():
    settings, project = setup(CHECK)
    base = project.parent
    print(base, flush=True)
    fixture = base / "fixture.py"
    fixture.write_text(FIXTURE)
    smoke = [sys.executable, "-B", "check.py"]
    tests = [smoke, [sys.executable, "-B", str(fixture), str(base)]]
    config._atomic_write(settings.home / "projects.json", json.dumps({str(project): {"tests": tests}}))
    # 只包装本次主控的命令；worker 由 MCP 按临时 Hub 的 config.json 启动，不经过 wrapper。
    lead = replace(settings, kiro_cmd=[sys.executable, str(Path(__file__).resolve()), "--inject-cli", str(base),
                                       *settings.kiro_cmd])
    main = hub.delegate("kiro", PROMPT, str(project), 900, lead, source="web",
                        reviewer="claude", preferred_worker="kiro")["task_id"]
    (base / "main.id").write_text(main)
    print(main, flush=True)
    previous = None
    start = time.monotonic()
    while time.monotonic() - start < 2400:
        row = main_detail.find(settings, main)
        state = [(a["role"], a["worker"], a["status"]) for a in row["attempts"]]
        if state != previous:
            print(state, flush=True)
            previous = state
        if not any(a["status"] == "running" for a in row["attempts"]):
            break
        time.sleep(1)
    verify(base)


def verify(base):
    main = (base / "main.id").read_text().strip()
    settings = replace(config.load_settings(), home=base / "hub")
    detail = main_detail.build(settings, main)
    assert detail["report"]["completed"], (detail["state"], detail.get("error"))
    first = hub.get(main, settings)
    rejected = hub.get(first["review_id"], settings)
    fix = hub.get(rejected["autofix_id"], settings)
    final = hub.get(fix["review_id"], settings)
    assert rejected["worker"] == final["worker"] == "claude"
    assert rejected["verdict_value"] == "fail" and final["verdict_value"] == "pass"
    assert first["validation"] == fix["validation"] == "passed"
    assert "INJECTED SIGN ERROR" in first["validation_tail"] and "SIGNED PASS" in fix["validation_tail"]
    assert detail["current_id"] == rejected["autofix_id"] and detail["review_id"] == fix["review_id"]
    assert not detail["needs_attention"] and not intervention.inbox(settings)
    assert len(detail["attempts"]) == 7 and len(detail["units"]) == 2
    plus, minus = sorted(detail["units"], key=lambda u: u["attempt_count"])
    assert plus["attempt_count"] == 1 and minus["attempt_count"] == 2
    assert all(u["done"] and u["worker"] == "kiro" for u in (plus, minus))
    uid = minus["unit_id"]
    meta = hub._read_meta(hub.task_path(rejected["autofix_id"], settings))
    assert meta["source"] == "autofix" and meta["continue_of"] == main
    scope = meta["recovery"]
    assert set(scope) == {uid}
    assert any(i["file"] == "minus.py" and i["unit_id"] == uid and not i["needs_human"]
               for i in rejected["review_issues"])
    original, retry = [a for a in detail["attempts"] if a.get("unit_id") == uid]
    assert retry["links"]["retry_of"] == original["task_id"] == scope[uid]["retry_of"]
    for tid, name in [(plus["task_id"], "plus.py"), (original["task_id"], "minus.py"),
                      (retry["task_id"], "minus.py")]:
        assert hub.get(tid, settings)["changed_files"] == [name]
    assert (base / "project/check.py").read_text() == CHECK
    assert (base / "project/plus.py").read_bytes() == (base / "plus.snapshot").read_bytes()
    injected = base / "minus.injected"  # 旧证据由验收命令注入，没有此文件
    assert not injected.exists() or injected.read_text() == BAD_MINUS
    assert (base / "project/minus.py").read_text() != BAD_MINUS
    print("PASS", main, uid, retry["task_id"], flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inject-cli"]:
        sys.exit(wrap_cli(sys.argv[2], sys.argv[3:]))
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", type=Path, help="只读复核已有记录")
    args = parser.parse_args()
    if args.verify:
        verify(args.verify.resolve(strict=True))
    else:
        run()
