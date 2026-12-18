"""真实终审与精准返工验收。仅向新建临时项目注入一次符号错误。"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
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

# 仅由临时 Hub 的主控验收命令运行。首次冒烟通过后制造回归，复验时检查完整契约。
INJECT = """from pathlib import Path
import sys
assert Path.cwd().resolve() == Path(sys.argv[1])
sys.path.insert(0, str(Path.cwd()))
from plus import plus
from minus import minus
assert minus(2, 7) == -5 and plus(-2, 7) == 5
marker = Path.cwd().parent / 'plus.snapshot'
if marker.exists():
    assert marker.read_bytes() == Path('plus.py').read_bytes()
    print('SIGNED PASS')
else:
    assert not Path('minus.py').is_symlink()
    marker.write_bytes(Path('plus.py').read_bytes())
    Path('minus.py').write_text('def minus(a, b):\\n    return abs(a - b)\\n')
    print('INJECTED SIGN ERROR')
"""


def run():
    settings, project = setup(CHECK)
    base = project.parent
    print(base, flush=True)
    injector = base / "fixture.py"
    injector.write_text(INJECT)
    smoke = [sys.executable, "-B", "check.py"]
    tests = [smoke, [sys.executable, "-B", str(injector), str(project)], smoke]
    config._atomic_write(settings.home / "projects.json", json.dumps({str(project): {"tests": tests}}))
    main = hub.delegate("kiro", PROMPT, str(project), 900, settings, source="web",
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
    print("PASS", main, uid, retry["task_id"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", type=Path, help="只读复核已有记录")
    args = parser.parse_args()
    if args.verify:
        verify(args.verify.resolve(strict=True))
    else:
        run()
