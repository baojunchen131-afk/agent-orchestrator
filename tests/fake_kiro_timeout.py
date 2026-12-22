"""测试超时恢复用的假 kiro-cli：模拟不同超时场景。

通过环境变量 FAKE_KIRO_MODE 控制行为：
- timeout_once: 第一轮超时，第二轮成功
- always_timeout: 每轮都超时
- sleep_long: 长睡眠（用于取消测试）

不调用真实模型。
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json  # noqa: E402

# 会话存储
_store = Path(os.environ.get("FAKE_HUB_HOME", "/tmp")) / "fake_kiro_timeout_sessions.json"
_sessions = json.loads(_store.read_text()) if _store.exists() else []

if "--list-sessions" in sys.argv:
    print(json.dumps([{"cwd": os.getcwd(), "sessions": _sessions}]))
    sys.exit(0)

prompt = sys.argv[-1]
resume = sys.argv[sys.argv.index("--resume-id") + 1] if "--resume-id" in sys.argv else None
mode = os.environ.get("FAKE_KIRO_MODE", "timeout_once")

# 生成或复用会话 ID
if resume is None:
    session_id = f"sess-timeout-{len(_sessions) + 1}"
    _sessions.append({"sessionId": session_id, "title": prompt[:120], "messageCount": 1})
    _store.write_text(json.dumps(_sessions))
    agent = sys.argv[sys.argv.index("--agent") + 1]
    print(f"agent={agent}")
else:
    session_id = resume
    print(f"resumed {session_id} agent={sys.argv[sys.argv.index('--agent') + 1]}")

# 根据模式执行不同行为
if mode == "timeout_once":
    if resume is None:
        # 第一轮：睡眠 2 秒模拟超时
        time.sleep(2)
        # 模拟网络中断错误
        print("Kiro is having trouble responding right now: dispatch failure", file=sys.stderr)
        print("error sending request for url (https://runtime.us-east-1.kiro.dev/)", file=sys.stderr)
        sys.exit(1)
    else:
        # 第二轮：立即成功
        print("## 结论\n完成\n## 子任务\n续跑：" + prompt.splitlines()[0] + "\n## 需要用户决定的事项\n无")
        sys.exit(0)

elif mode == "always_timeout":
    # 每轮都超时
    time.sleep(2)
    print("Kiro is having trouble responding right now: dispatch failure", file=sys.stderr)
    print("error sending request for url (https://runtime.us-east-1.kiro.dev/)", file=sys.stderr)
    sys.exit(1)

elif mode == "sleep_long":
    # 长睡眠用于取消测试
    time.sleep(60)
    print("## 结论\n完成")
    sys.exit(0)

else:
    # 默认行为：成功
    print("## 结论\n完成\n## 子任务\n自己：" + prompt.splitlines()[0] + "\n## 需要用户决定的事项\n无")
    sys.exit(0)
