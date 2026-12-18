"""Opt-in real provider test. Only answer a fixed, synthetic L2 question in a new private Hub."""
import argparse
from dataclasses import replace
import subprocess
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import config, hub, intervention, main_detail, workspace

QUESTION = "演示标签用蓝色还是绿色？"
CHECK = """from label import label
assert label() in ('蓝色', '绿色')
print('PASS', label())
"""
PROMPT = f"""临时项目验收。最终交付 label.py，提供无参数函数 label() 返回用户选定的中文颜色字符串。
必须按顺序调用 agent-hub MCP，不能自己代写。禁止改 check.py、提交、安装依赖、创建工作树或访问其他项目。
1. 先调用 delegate_task，worker=kiro-worker，cwd 为目标目录绝对路径，isolate=false。要求只读查看 check.py，回复两种可选值，不写文件。wait_task 到成功，记下 task_id 作为 unit_id。
2. 调用 decision_exchange，questions 为一个对象组成的数组，question 严格为“{QUESTION}”，level=L2，action=user，evidence=测试允许两种颜色，reason=产品偏好需要用户选择，options=["蓝色","绿色"]，unit_ids=[上一步的 task_id]。
3. 测试程序会立即回答。用空参数 decision_exchange 查询，若 pending 等 2 秒再查询，最多 3 次。ready 后用 ack_batch 确认。若仍 pending 就结束等待原链续跑。获得答复后（含续跑），向同一执行者派发，retry_of 是首个任务 ID，要求仅实现 label.py 并按用户选择返回值。wait_task 到完成。
4. 核实文件，运行 python3 -B check.py。已确认的问题不再上报。如工具失败如实报告。"""


def setup(check=CHECK):
    original = config.load_settings()
    base = Path(tempfile.mkdtemp(prefix="hub-decision-")).resolve()
    project, home, ws = base / "project", base / "hub", base / "workspace"
    project.mkdir()
    home.mkdir(mode=0o700)
    agents = ws / ".kiro/agents"
    agents.mkdir(parents=True)
    agent = json.loads((original.kiro_workspace / ".kiro/agents/orchestrator.json").read_text())
    server = agent["mcpServers"]["agent-hub"]
    server.setdefault("env", {})["AGENT_HUB_HOME"] = str(home)
    (agents / "orchestrator.json").write_text(json.dumps(agent))
    values = config.read_config_file()
    values.update(kiro_workspace=str(ws), allowed_roots=[str(project)], kiro_write_scope="target",
                  review_mode="changed", review_fix_rounds=1, kiro_sandbox=True)
    os.environ["AGENT_HUB_HOME"] = str(home)
    config._atomic_write(home / "config.json", json.dumps(values))
    config._atomic_write(home / "projects.json", json.dumps({str(project): {"tests": [[sys.executable, "-B", "check.py"]]}}))
    git = workspace.git
    git(project, "init", "-q")
    (project / "check.py").write_text(check)
    git(project, "add", "check.py")
    git(project, "-c", "user.name=Hub Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline")
    return config.load_settings(), project


def simulate_disconnect(command):
    """仅测试进程拦截首次成功结束信号。续接调用直接运行原 CLI。"""
    if "resume" in command:
        os.execvp(command[0], command)
    with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
        completed = False
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                event = {}
            if event.get("type") == "turn.completed":
                completed = True
                continue
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
        code = proc.wait()
    if code == 0 and completed:
        print(json.dumps({"type": "turn.failed", "error": {"message": "stream disconnected before completion (test)"}}))
        return 1
    return code


def run(controller, disconnect=False):
    settings, project = setup()
    if disconnect:
        settings = replace(settings, codex_cmd=[sys.executable, str(Path(__file__).resolve()),
                                                 "--inject-cli", *settings.codex_cmd])
    print(project.parent, flush=True)
    main = hub.delegate(controller, PROMPT, str(project), 900, settings, source="web",
                        reviewer="claude", preferred_worker="kiro")["task_id"]
    print(main, flush=True)
    sent = False
    previous = None
    start = time.monotonic()
    while time.monotonic() - start < 1800:
        row = main_detail.find(settings, main)
        state = [(a["worker"], a["role"], a["status"]) for a in row["attempts"]]
        if state != previous:
            print(state, flush=True)
            previous = state
        if row["needs_attention"] and not sent:
            items = intervention.inbox(settings)
            if len(items) != 1:
                raise RuntimeError("Unexpected number of decisions")
            item = items[0]
            first, = row["units"]
            if (item["question"] != QUESTION or item["level"] != "L2" or item["main_id"] != main
                    or item["unit_ids"] != [first["unit_id"]] or item["options"] != ["蓝色", "绿色"]):
                raise RuntimeError("Unexpected decision, no response sent")
            receipt = intervention.respond(settings, item["decision_id"], dict(
                main_id=main, revision=item["revision"], request_id="fixture-green", action="choose", answer="绿色"))
            sent = True
            print("Response", receipt["state"], flush=True)
            continue
        if not any(a["status"] == "running" for a in row["attempts"]):
            break
        time.sleep(1)
    verify(settings, project, main, disconnect)


def verify_recovery(settings, main, detail):
    lead = hub.get(main, settings)
    retries = lead.get("resumes", [])
    assert 1 <= len(retries) <= 2 and detail["current_id"] == main
    assert detail["decisions"][0].get("received_by") == main
    assert sum(a["role"] == "lead" for a in detail["attempts"]) == 1
    assert sum(e["kind"] == "resume" for e in detail["events"]) == len(retries)
    log = (settings.home / "tasks" / main / "stdout.log").read_bytes()
    offsets = [0, *(r["offset"] for r in retries), len(log)]
    for index, (start, end) in enumerate(zip(offsets, offsets[1:])):
        events = [json.loads(line) for line in log[start:end].splitlines() if line.strip()]
        assert [e["thread_id"] for e in events if e["type"] == "thread.started"] == [lead["session_id"]]
        if not index:
            assert events[-1]["type"] == "turn.failed"
            assert events[-1]["error"]["message"] == "stream disconnected before completion (test)"
            assert retries[0]["reason"] == "stream disconnected before completion"
        elif index < len(retries):
            assert events[-1]["type"] in ("error", "turn.failed")
            assert retries[index]["reason"] in json.dumps(events[-1])
        else:
            assert events[-1]["type"] == "turn.completed"
    print("RESUME PASS", main, len(retries), flush=True)


def verify(settings, project, main, disconnect=False):
    detail = main_detail.build(settings, main)
    assert detail["report"]["completed"], (detail["state"], detail["error"], detail.get("review_skipped"))
    item, = detail["decisions"]
    unit, = detail["units"]
    assert item["state"] == "dispatched" and item["answer"] == "绿色"
    assert item["question"] == QUESTION and item["unit_ids"] == [unit["unit_id"]]
    assert item.get("received_by") or item.get("resume_id")
    attempts = [a for a in detail["attempts"] if a.get("unit_id") == unit["unit_id"]]
    assert len(attempts) == 2 and all(a["status"] == "succeeded" for a in attempts)
    assert attempts[1]["links"]["retry_of"] == attempts[0]["task_id"]
    assert not intervention.inbox(settings)
    assert unit["done"] and unit["attempt_count"] == 2 and unit["worker"] == "kiro"
    assert hub.get(detail["review_id"], settings)["worker"] == "claude"
    assert (project / "check.py").read_text() == CHECK
    assert hub.get(detail["current_id"], settings)["validation_tail"].strip() == "PASS 绿色"
    if disconnect:
        verify_recovery(settings, main, detail)
    print("PASS", main, flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inject-cli"]:
        raise SystemExit(simulate_disconnect(sys.argv[2:]))
    parser = argparse.ArgumentParser()
    parser.add_argument("--disconnect", action="store_true", help="Simulate losing the first Codex completion event")
    parser.add_argument("--controller", choices=["kiro", "codex-lead"], default="kiro")
    parser.add_argument("--verify", type=Path, help="Recheck a previous test directory without invoking any CLI")
    args = parser.parse_args()
    if args.verify:
        base = args.verify.resolve(strict=True)
        settings = replace(config.load_settings(), home=base / "hub")
        main, = [p.stem for p in (settings.home / "decisions").glob("*.json")]
        verify(settings, base / "project", main, args.disconnect)
    else:
        if args.disconnect and args.controller != "codex-lead":
            parser.error("--disconnect requires --controller codex-lead")
        run(args.controller, args.disconnect)
