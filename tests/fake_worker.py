"""测试用的假 worker：模拟 dsh / codebuddy 的命令行行为，不调用任何模型。

prompt 中包含 SLEEP 时睡 60 秒；包含 FAIL 时以退出码 3 退出。
带 -p 参数时模拟 codebuddy：prompt 从 stdin 读，输出一行 JSON。
"""
import json
import os
import sys
import time

args = sys.argv[1:]
wb_mode = "-p" in args
prompt = sys.stdin.read() if wb_mode else args[-1]

if "PARALLEL_WRITE" in prompt:
    from pathlib import Path
    Path("old.py").write_text(Path.cwd().name)
    time.sleep(0.3)

if "STRUCTURED_ERROR" in prompt:
    print(json.dumps({"type": "result", "is_error": True, "result": "worker failure"} if wb_mode else
                     {"type": "final", "reason": {"kind": "error"}, "text": "worker failure"}))
    sys.exit(0)

if "SLEEP" in prompt:
    time.sleep(60)
if "FAIL" in prompt:
    print("boom", file=sys.stderr)
    sys.exit(3)

if "NOAUTH" in prompt:  # 模拟未登录：退出码 0、stdout 为空
    print("Authentication required. Please use /login command to sign in to your account", file=sys.stderr)
    sys.exit(0)

reply = f"done in {os.getcwd()}: {prompt.splitlines()[0]}"
if wb_mode:
    print(json.dumps({"type": "result", "is_error": False, "result": reply, "session_id": "s1"}))
else:
    print(reply)
