"""测试用的假 kiro-cli：模拟 `kiro-cli chat --no-interactive --agent orchestrator ... <prompt>`。

prompt 中含 SPAWN 时，像真实主控那样通过 hub（source=mcp）派发一个 dsh 子任务（SLEEP），
然后自己也睡 60 秒，用来测试父子关联和级联取消。
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json  # noqa: E402

# 会话存储：模拟 kiro-cli 按运行目录保存会话；FLAKY 模式用来测试网络中断后的续跑
_store = Path(os.environ.get("FAKE_HUB_HOME", "/tmp")) / "fake_kiro_sessions.json"
_sessions = json.loads(_store.read_text()) if _store.exists() else []
if "--list-sessions" in sys.argv:
    print(json.dumps([{"cwd": os.getcwd(), "sessions": _sessions}]))
    sys.exit(0)
prompt = sys.argv[-1]
resume = sys.argv[sys.argv.index("--resume-id") + 1] if "--resume-id" in sys.argv else None
if resume is None:
    _sessions.append({"sessionId": f"sess-{len(_sessions) + 1}", "title": prompt[:120], "messageCount": 1})
    _store.write_text(json.dumps(_sessions))
    agent = sys.argv[sys.argv.index("--agent") + 1]
    print(f"agent={agent}")
else:
    print(f"resumed {resume} agent={sys.argv[sys.argv.index('--agent') + 1]}")
    print("## 结论\n完成\n## 子任务\n续跑：" + prompt.splitlines()[0])
    sys.exit(0)
if "FLAKY" in prompt or "NETFAIL" in prompt:
    print("Kiro is having trouble responding right now: dispatch failure", file=sys.stderr)
    print("error sending request for url (https://runtime.us-east-1.kiro.dev/)", file=sys.stderr)
    sys.exit(1)
if "SPAWN" in prompt:
    from agent_hub import hub
    from agent_hub.config import Settings
    home = Path(os.environ["FAKE_HUB_HOME"])
    work = Path(os.environ["FAKE_HUB_WORK"])
    settings = Settings(home=home, allowed_roots=(work,), dsh_cmd=[sys.executable, os.environ["FAKE_WORKER"]])
    child = hub.delegate("dsh", "SLEEP", str(work), None, settings, source="mcp")
    print("spawned", child["task_id"], flush=True)
    time.sleep(60)
if "WRITE" in prompt:
    target = prompt.split("目标项目目录：", 1)[1].split("\n", 1)[0].strip()
    Path(target, "new_file.py").write_text("x = 1  # " + ("BUGGY" if "BUGGY" in prompt else "ok") + "\n")
print("\x1b[32m> 正在处理\x1b[0m")
print(f"cwd={os.getcwd()}")
print("## 结论\n完成\n## 子任务\n自己：" + prompt.splitlines()[0])
