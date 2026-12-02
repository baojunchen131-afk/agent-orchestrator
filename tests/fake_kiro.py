"""测试用的假 kiro-cli：模拟 `kiro-cli chat --no-interactive --agent orchestrator ... <prompt>`。

prompt 中含 SPAWN 时，像真实主控那样通过 hub（source=mcp）派发一个 dsh 子任务（SLEEP），
然后自己也睡 60 秒，用来测试父子关联和级联取消。
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
prompt = sys.argv[-1]
if "SPAWN" in prompt:
    from agent_hub import hub
    from agent_hub.config import Settings
    home = Path(os.environ["FAKE_HUB_HOME"])
    work = Path(os.environ["FAKE_HUB_WORK"])
    settings = Settings(home=home, allowed_roots=(work,), dsh_cmd=[sys.executable, os.environ["FAKE_WORKER"]])
    child = hub.delegate("dsh", "SLEEP", str(work), None, settings, source="mcp")
    print("spawned", child["task_id"], flush=True)
    time.sleep(60)
print("\x1b[32m> 正在处理\x1b[0m")
print(f"cwd={os.getcwd()}")
print("## 结论\n完成\n## 子任务\n自己：" + prompt.splitlines()[0])
