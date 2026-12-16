"""Live parallel Worker test through Hub, independent of the Kiro planner."""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_hub import hub, workspace
from agent_hub.config import load_settings

jobs = {
    "codex": ("add.py", "使用 apply_patch 创建 add.py，定义 add(a,b) 返回 a+b。"),
    "dsh": ("sub.py", "创建 sub.py，定义 sub(a,b) 返回 a-b。"),
    "workbuddy": ("USAGE.md", "创建 USAGE.md，记录 add(2,3) 和 sub(2,3) 的结果 5 和 -1。"),
}


async def main():
    settings = load_settings()
    root = Path(tempfile.mkdtemp(prefix="hub-workers-", dir=settings.kiro_workspace))
    print(root, flush=True)
    git = workspace.git
    git(root, "init", "-q")
    git(root, "config", "user.name", "Hub Test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "commit", "--allow-empty", "-qm", "baseline")
    tasks = {}
    for worker, (_, prompt) in jobs.items():
        tree = workspace.create(root, root.name + "-" + worker, True)
        t = hub.delegate(worker, prompt + " 不要运行 Python 或生成缓存，只编辑此文件，不提交，不操作其他目录，不装依赖。", str(tree),
                         360, settings, source="web")
        print(worker, t["task_id"], flush=True)
        tasks[worker] = t

    async def finish(task):
        while (result := await hub.wait(task["task_id"], 30, settings))["status"] == "running":
            pass
        print(result["worker"], result["status"], result["duration_s"], flush=True)
        return result

    results = await asyncio.gather(*(finish(t) for t in tasks.values()))
    overlap = min(r["finished_at"] for r in results) - max(r["finished_at"] - r["duration_s"] for r in results)
    print("Overlap", overlap)
    assert overlap > 0 and all(r["status"] == "succeeded" for r in results)
    for worker, task in tasks.items():
        path = Path(task["cwd"])
        name = jobs[worker][0]
        assert git(path, "status", "--porcelain") == "?? " + name
        git(path, "add", "--", name)
        git(path, "commit", "-qm", worker)
        git(root, "merge", "--no-edit", "--no-ff", "agent/" + path.name)
        workspace.release(root, path.name, path)
    print("Merged", git(root, "ls-files"), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
