"""Opt-in real claude-bailian lead + Worker and independent Codex judge."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import config, hub, workspace

s = config.load_settings()
git = workspace.git


def launch():
    root = Path(tempfile.mkdtemp(prefix="hub-bailian-", dir=s.kiro_workspace))
    print(root, flush=True)
    git(root, "init", "-q")
    git(root, "config", "user.name", "Hub Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "check.py").write_text("from plus import plus\nassert plus(2,3)==5 and plus(-5,3)==-2\n")
    git(root, "add", "check.py")
    git(root, "commit", "-qm", "baseline")
    prompt = ("仅操作这个临时测试仓库。必须且仅调用一次 mcp__agent_hub__delegate_task，worker=claude，"
              f"cwd={root}，isolate=false。让子任务独立写 plus.py 定义 plus(a,b) 返回 a+b。"
              "用 wait_task 等待完成。你本人用 Read 检查实现，若正确请用 Write 只创建 USAGE.md，"
              "解释 plus(2,3) 的结果。禁止代写 plus.py。不要修改 check.py，不提交，不安装依赖。"
              "若没有 MCP 工具或子任务失败立即报告失败。校验交给外部脚本，不必运行命令。")
    return hub.delegate("claude-lead", prompt, str(root), 600, s, source="web", reviewer="codex",
                        economy=True, preferred_worker="claude")["task_id"]


if __name__ == "__main__":
    task = sys.argv[1] if len(sys.argv) > 1 else launch()
    print(task, flush=True)
    last = None
    for _ in range(500):
        d = hub.detail(task, s)
        state = d["delivery"], [(c["worker"], c["status"]) for c in d["children"]]
        if state != last:
            print(state, flush=True)
            last = state
        if d["delivery"] not in ("running", "reviewing", "fixing", "validating"):
            break
        time.sleep(3)
    assert d["delivery"] in ("reviewed", "passed") and d["review_worker"] == "codex"
    assert d["review"]["verdict"]["verdict"] == "pass"
    assert state[1] == [("claude", "succeeded")]
    assert git(Path(d["cwd"]), "status", "--porcelain").splitlines() == ["?? USAGE.md", "?? plus.py"]
    print("PASS", d["review_pair"])
