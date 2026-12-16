import json
import sys

args = sys.argv[1:]
assert args[:2] == ["exec", "--json"]
scope = args[args.index("--sandbox") + 1]
assert scope in ("workspace-write", "read-only")
assert args[-1] == "-"
sid = "01a27dd3-2b7c-7793-b6ca-ea9d6a5ca061"
prompt = sys.stdin.read()
if scope == "read-only":
    prompt = '```json' + chr(10) + '{"verdict":"pass","summary":"ok","issues":[]}' + chr(10) + '```'
elif "WRITE_DEMO" in prompt:
    from pathlib import Path
    Path("new_file.py").write_text("x = 1")
    prompt = "done"
if "resume" in args:
    assert args[-3:] == ["resume", sid, "-"]
print(json.dumps({"type": "thread.started", "thread_id": sid}))
print('{"type":"turn.started"}')
if prompt.startswith("FAIL"):
    print('{"type":"turn.failed","error":{"message":"failed turn"}}')
else:
    print('{"type":"error","message":"retrying"}')
    print('{"type":"item.completed","item":{"type":"agent_message","phase":"commentary","text":"starting"}}')
    if not prompt.startswith("EMPTY"):
        print(json.dumps({"type": "item.completed", "item": {"type": "agent_message",
                          "phase": "final_answer", "text": prompt if scope == "read-only" else prompt.splitlines()[0]}}))
    print('{"type":"turn.completed","usage":{"input_tokens":30,"output_tokens":4}}')
