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


def acceptance_block(prompt):
    """主控提示里有冻结清单时，像真实主控那样逐项输出 hub_acceptance（双阶段监工也会带上计划清单）。"""
    if "hub_acceptance" not in prompt or "验收清单（第" not in prompt:
        return ""
    lines = prompt.rsplit("验收清单（第", 1)[1].splitlines()[1:]
    ids = []
    for line in lines:
        if not line.startswith("- "):
            break
        ids.append(line[2:].split("：", 1)[0])
    rows = [{"id": i, "passed": True, "evidence": "fake: 本轮已检查"} for i in ids]
    return "\n```hub_acceptance\n" + json.dumps({"items": rows}, ensure_ascii=False) + "\n```"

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
    if "确认端口8080" in prompt:
        Path(os.environ["FAKE_HUB_WORK"], "new_file.py").write_text("port = 8080\n")
    if "独立审查" in prompt:  # 自动修复：把 BUGGY 改掉（HUMANQ 不动，那是要用户定的）
        target = Path(os.environ["FAKE_HUB_WORK"], "new_file.py")
        if target.exists():
            target.write_text(target.read_text().replace("BUGGY", "fixed"))
    print("## 结论\n完成\n## 子任务\n续跑：" + prompt.splitlines()[0] + "\n## 需要用户决定的事项\n无" + acceptance_block(prompt))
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
    tags = " ".join(t for t in ("BUGGY", "HUMANQ") if t in prompt) or "ok"
    Path(target, "new_file.py").write_text("x = 1  # " + tags + "\n")
if "MESSREPO" in prompt:  # 模拟 agent 切分支、覆盖用户自己没提交的改动
    import subprocess
    target = prompt.split("目标项目目录：", 1)[1].split("\n", 1)[0].strip()
    Path(target, "mine.txt").write_text("被 agent 覆盖\n")
    subprocess.run(["git", "-C", target, "switch", "-qc", "agent-branch"], capture_output=True)
if "SHELLWRITE" in prompt:  # 模拟 Kiro 用 shell 重定向往目标目录外写文件
    import subprocess
    dest = prompt.split("SHELLWRITE", 1)[1].split()[0]
    rc = subprocess.run(["/bin/sh", "-c", f"echo x > {dest}"], capture_output=True).returncode
    print("shellwrite=" + ("ok" if rc == 0 else "denied"))
print("\x1b[32m> 正在处理\x1b[0m")
print(f"cwd={os.getcwd()}")
human = "\n- 默认端口用 80 还是 8080 需要你定" if "ASKHUMAN" in prompt else "\n无"
print("## 结论\n完成\n## 子任务\n自己：" + prompt.splitlines()[0] + "\n## 需要用户决定的事项" + human + acceptance_block(prompt))

if "PORTQUESTION" in prompt:
    print("```hub_issue")
    print(json.dumps({"question": "使用哪个端口？", "evidence": "配置为空", "reason": "需要业务确认",
                      "level": "L2", "action": "user"}))
    print("```")
if "WAITDECISION" in prompt:
    for _ in range(200):
        if Path(os.environ["FAKE_HUB_WORK"], "finish-decision").exists():
            break
        time.sleep(.05)
