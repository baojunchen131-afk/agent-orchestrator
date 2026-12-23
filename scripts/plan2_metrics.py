"""Plan2 代码指标，统一口径（见 plan2.md 第 1 节）。只读扫描生产源码，不加载 Hub 配置。

- 行数：文件物理行数（含空行和注释）。
- 函数长度：Python AST 的 end_lineno - lineno + 1，含签名、文档字符串和注释，不含装饰器。
- 直接依赖：按文件去重，计入函数内导入和相对导入，不计动态加载与子进程入口。
- 统计范围：agent_hub 包递归，含子包。

用法：.venv/bin/python scripts/plan2_metrics.py [--json]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan2_baseline import scan  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "agent_hub"


def metrics(root: Path = ROOT) -> dict:
    data = scan(root)
    sizes = {}
    import ast
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root.parent).with_suffix("").parts
        name = ".".join(rel[:-1] if rel[-1] == "__init__" else rel)
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sizes[f"{name}.{node.name}"] = node.end_lineno - node.lineno + 1
    hub = root / "hub.py"
    return {
        "hub_lines": len(hub.read_text(encoding="utf-8").splitlines()),
        "hub_functions": data["hub_functions"],
        "delegate": sizes.get("agent_hub.hub.delegate"),
        "runner_run": sizes.get("agent_hub.runner.run"),
        "hub_importers": len(data["hub_importers"]),
        "hub_importer_names": data["hub_importers"],
        "files": data["files"],
        "lines": data["lines"],
        "over_80": dict(sorted(((k, v) for k, v in sizes.items() if v > 80), key=lambda kv: -kv[1])),
    }


if __name__ == "__main__":
    m = metrics()
    if "--json" in sys.argv:
        print(json.dumps(m, ensure_ascii=False, indent=2))
    else:
        print(f"hub.py {m['hub_lines']} 行 / {m['hub_functions']} 个顶层函数 · delegate {m['delegate']} 行 · "
              f"runner.run {m['runner_run']} 行 · 直接导入 hub 的生产模块 {m['hub_importers']} 个 · "
              f"生产包 {m['files']} 个文件 {m['lines']} 行 · 超过 80 行的顶层函数 {len(m['over_80'])} 个")
