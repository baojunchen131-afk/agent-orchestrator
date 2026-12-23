"""测试用的假 dsh：模拟 --json 事件流（会话、文本、多步用量、最终回答），不调用模型。

prompt 含 NOFINAL 时不输出 final 事件；含 ERRFINAL 时 final 的 reason 为 error。
"""
import json
import os
import sys

args = sys.argv[1:]
assert "--json" in args and args[:2] == ["--profile", "headless"]
prompt = args[-1]
patch = args[args.index("--patch") + 1] if "--patch" in args else ""
dirs = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
events = [{"type": "session", "sessionId": "dsh-session-1"},
          {"type": "thinking", "text": "想一想"},
          {"type": "text", "text": f"patch={os.path.basename(patch)} dirs={len(dirs)} "},
          {"type": "status", "phase": "step_end", "usage": {"inputTokens": 5, "outputTokens": 2, "cacheReadTokens": 1}},
          {"type": "status", "phase": "step_end", "usage": {"inputTokens": 7, "outputTokens": None}},
          {"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}},
          {"type": "text", "text": "完成"}]
if "NOFINAL" not in prompt:
    reason = {"kind": "error"} if "ERRFINAL" in prompt else {"kind": "completed"}
    events.append({"type": "final", "text": "最终回答", "reason": reason})
for e in events:
    print(json.dumps(e, ensure_ascii=False))
