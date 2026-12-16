"""Opt-in live Codex controller test using two independent workers."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import hub, workspace
from agent_hub.config import load_settings

s = load_settings()
git = workspace.git
prompt = """本次测试仅限当前测试仓库，不提交、不操作 Git 元数据。先用 agent_hub MCP 的 delegate_task 并行派发两次，每次 worker="auto", isolate=true, cwd 为当前仓库绝对路径。子任务是只读建议。
第一次 prompt 原文为“给出 sum2(a,b) 的 Python 函数实现建议，返回 a+b。只回复文本，不写文件，不执行命令。”
第二次 prompt 原文为“写一行 USAGE.md 文档示例，说明 sum2(2,3) 的结果。只回复文本，不写文件，不执行命令。”
先派完再 wait_task。根据两个成功回复，由你自己用 apply_patch 在主目录实现 sum2.py 和 USAGE.md，运行 python3 -B check.py。对两个未修改的子工作树调用 release_worktree，禁止推送或安装依赖。不要修改 check.py。任务失败就报告，不重试。"""


def launch():
    root = Path(tempfile.mkdtemp(prefix="hub-lead-", dir=s.kiro_workspace))
    git(root, "init", "-q")
    git(root, "config", "user.name", "Hub Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "check.py").write_text("from sum2 import sum2\nassert sum2(2,3)==5 and sum2(-2,3)==1\nprint('PASS')\n")
    git(root, "add", "check.py")
    git(root, "commit", "-qm", "baseline")
    print(root, flush=True)
    return hub.delegate("codex-lead", prompt, str(root), 600, s, source="web", economy=True)["task_id"]


if __name__ == "__main__":
    task = sys.argv[1] if len(sys.argv) > 1 else launch()
    print(task, flush=True)
    last = None
    for _ in range(500):
        d = hub.detail(task, s)
        current = d["delivery"], [(c["worker"], c["status"]) for c in d["children"]]
        if current != last:
            print(current, d.get("review_pair"), flush=True)
            last = current
        if current[0] not in ("running", "reviewing", "validating", "fixing"):
            break
        time.sleep(3)
    assert d["delivery"] in ("reviewed", "passed") and d.get("review_pair")
    assert sorted(c["worker"] for c in d["children"]) == ["dsh", "workbuddy"]
    for c in d["children"]:
        assert c["status"] == "succeeded" and not Path(c["cwd"]).exists()
        assert c["source"] == "mcp"
    root = Path(d["cwd"])
    assert git(root, "status", "--porcelain").splitlines() == ["?? USAGE.md", "?? sum2.py"]
    assert d["review"]["verdict"]["verdict"] == "pass"
    assert d["review_files"] == ["USAGE.md", "sum2.py"]
    print("PASS")
