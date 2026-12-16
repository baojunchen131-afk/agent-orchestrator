"""Opt-in live smoke test. Uses configured providers and a disposable local repo."""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import hub, workspace
from agent_hub.config import load_settings

s = load_settings()
git = workspace.git
prompt = """真实并行集成测试，仅操作目标测试仓库。必须在等待任何结果前连续调用三次 agent-hub delegate_task，每次 isolate=true，cwd 为目标仓库根目录。
1. codex 只新建 add.py 定义 add(a,b) 返回 a+b。
2. dsh 只新建 sub.py 定义 sub(a,b) 返回 a-b。
3. workbuddy 只新建 USAGE.md，给出 add(2,3) 和 sub(2,3) 示例及结果。
每个 worker 只在分配的 cwd 写一个文件，不提交，不运行整体测试。不可自己代写。某次派发失败请记录具体原因，继续其他任务。等全部结束，在各返回 cwd 检查，分别提交成功改动并逐个合入目标仓库，运行 python3 -B check.py。全部通过后对各已合并任务调用 release_worktree，保留分支。不推送，不改测试文件，不装依赖，不接触其他项目。简短汇报结果。"""


def launch():
    root = Path(tempfile.mkdtemp(prefix="hub-live-", dir=s.kiro_workspace))
    git(root, "init", "-q")
    git(root, "config", "user.name", "Hub Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "check.py").write_text("""from add import add
from sub import sub
from pathlib import Path
assert add(2, 3) == 5 and add(-1, 7) == 6
assert sub(2, 3) == -1 and sub(0, -3) == 3
assert all(x in Path('USAGE.md').read_text() for x in ('add', 'sub'))
print('PASS')
""")
    git(root, "add", "check.py")
    git(root, "commit", "-qm", "Test baseline")
    print(root, flush=True)
    return hub.delegate("kiro", prompt, str(root), 900, s, source="web")["task_id"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--codex"]
    if "--codex" not in sys.argv:
        prompt = prompt.replace("1. codex ", "1. dsh ")
    task = args[0] if args else launch()
    print(task, flush=True)
    previous = None
    deadline = time.monotonic() + 1800
    while True:
        info = hub.detail(task, s)
        children = info["children"]
        state = (info["status"], info["delivery"], [(c["task_id"], c["status"]) for c in children])
        if state != previous:
            print(state, flush=True)
            previous = state
        if info["delivery"] not in ("running", "reviewing", "fixing", "validating"):
            break
        if time.monotonic() > deadline:
            raise TimeoutError(f"Monitor timed out. Resume with {task}")
        time.sleep(3)
    failures = [c["task_id"] for c in children if c["status"] != "succeeded"]
    if failures or info["delivery"] not in ("reviewed", "passed"):
        raise SystemExit(f"FAIL: delivery={info['delivery']}, unsuccessful workers={failures}")
    root = Path(info["cwd"])
    mixed = "--codex" in sys.argv or (args and any(c["worker"] == "codex" for c in children))
    assert sorted(c["worker"] for c in children) == ["codex" if mixed else "dsh", "dsh", "workbuddy"]
    assert len({c["cwd"] for c in children}) == 3
    base = git(root, "rev-list", "--max-parents=0", "HEAD")
    assert git(root, "diff", "--name-only", base, "HEAD").splitlines() == ["USAGE.md", "add.py", "sub.py"]
    starts, ends = [], []
    for c in children:
        assert c["status"] == "succeeded"
        result = hub.get(c["task_id"], s)
        ends.append(result["finished_at"])
        starts.append(result["finished_at"] - result["duration_s"])
        branch = "agent/" + c["task_id"]
        git(root, "merge-base", "--is-ancestor", branch, "HEAD")
        files = git(root, "diff", "--name-only", base, branch).splitlines()
        expected = {"codex": ["add.py"], "dsh": ["sub.py"] if mixed else ["add.py", "sub.py"],
                    "workbuddy": ["USAGE.md"]}
        assert len(files) == 1 and files[0] in expected[c["worker"]]
        assert not Path(c["cwd"]).exists()
    overlap = min(ends) - max(starts)
    print("Overlap (seconds)", overlap)
    assert overlap > 0 and info["delivery"] in ("reviewed", "passed")
    assert not git(root, "status", "--porcelain")
    print("PASS")
