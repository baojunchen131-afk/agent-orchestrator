import json
import sys

args = sys.argv[1:]
assert args[:2] == ["exec", "--json"]
scope = args[args.index("--sandbox") + 1]
assert scope in ("workspace-write", "read-only")
assert args[-1] == "-"
sid = "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"
prompt = sys.stdin.read()
if "Agent Hub 规划者" in prompt:  # 只读规划：输出执行计划；BADPLAN 给出无法验证的计划，PLANFAIL 让本轮失败
    import os
    assert scope == "read-only" and "--skip-git-repo-check" in args and "mcp_servers" not in " ".join(args)
    assert "AGENT_HUB_PARENT_TASK" not in os.environ
    step = {"id": "S1", "title": "实现", "owner": "dsh", "acceptance": "pytest -q"}
    if "SLOWPLAN" in prompt:
        import time
        time.sleep(10)
    if "BADPLAN" in prompt:
        step.pop("acceptance")
    plan = {"summary": "先实现再测试", "steps": [step], "acceptance": ["pytest -q"], "risks": []}
    prompt = "FAIL" if "PLANFAIL" in prompt else "计划如下\n```json\n" + json.dumps(plan, ensure_ascii=False) + "\n```"
elif scope == "read-only":
    prompt = '```json' + chr(10) + '{"verdict":"pass","summary":"ok","issues":[]}' + chr(10) + '```'
elif "WRITE_DEMO" in prompt:
    from pathlib import Path
    Path("new_file.py").write_text("x = 1")
    prompt = "done"
if "resume" in args:
    assert args[-3:] == ["resume", sid, "-"]
print(json.dumps({"type": "thread.started", "thread_id": sid}))
print('{"type":"turn.started"}')
import os
mode = os.environ.get("FAKE_CODEX_DISCONNECT", "")
if mode and ("resume" not in args or mode == "always"):
    for n in (2, 3):
        print(json.dumps({"type": "error", "message": f"Reconnecting... {n}/5 (request timed out)"}), flush=True)
    if mode == "hang":
        import time
        time.sleep(120)
    if mode == "quota":
        print(json.dumps({"type": "turn.failed", "error": {"message": "429 quota exceeded"}}))
    sys.exit(1)
if mode == "wrong":
    print(json.dumps({"type": "thread.started", "thread_id": "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca062"}))
if mode:
    assert args.count("resume") == 1 and "继续原任务" in prompt
    assert "mcp_servers.agent_hub" in " ".join(args)
    prompt = "restored"
if prompt.startswith("FAIL"):
    print('{"type":"turn.failed","error":{"message":"failed turn"}}')
else:
    print('{"type":"error","message":"retrying"}')
    print('{"type":"item.completed","item":{"type":"agent_message","phase":"commentary","text":"starting"}}')
    if not prompt.startswith("EMPTY"):
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                          "phase": "final_answer", "text": prompt if scope == "read-only" else prompt.splitlines()[0]}}))
    print('{"type":"turn.completed","usage":{"input_tokens":30,"output_tokens":4}}')
