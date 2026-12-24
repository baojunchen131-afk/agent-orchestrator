"""C3：核心流程中按 Worker 名字判断的分支只减不增。新 Worker 通过适配器接入，不在这些文件里加名字判断。"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "agent_hub"
CORE = ["hub.py", "runner.py", "timeout_recovery.py", "routing.py", "orchestration", "execution", "tasks"]
NAMES = {"kiro", "dsh", "codex", "workbuddy", "claude"}
# C3 完成时的数量。去掉分支后同步调小；数量增加说明有新的 Worker 特例写进了核心流程。
# C2 完成时（5887184）为 hub.py 9、timeout_recovery.py 6、routing.py 4、orchestration 26、execution 14、tasks 17。
LIMITS = {"hub.py": 9, "runner.py": 0, "timeout_recovery.py": 6, "routing.py": 3, "orchestration": 23,
          "execution": 5, "tasks": 10}


def _files(entry):
    path = ROOT / entry
    return sorted(path.glob("*.py")) if path.is_dir() else [path]


def count(entry) -> int:
    total = 0
    for path in _files(entry):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Compare):
                continue
            values = [node.left, *node.comparators]
            for v in values:
                elts = v.elts if isinstance(v, (ast.Tuple, ast.List, ast.Set)) else [v]
                total += sum(1 for e in elts if isinstance(e, ast.Constant) and e.value in NAMES)
    return total


def test_name_branches_do_not_grow():
    counts = {entry: count(entry) for entry in CORE}
    assert all(counts[k] <= LIMITS[k] for k in CORE), counts
