"""只读扫描生产代码，输出 Plan2 迁移前后的静态依赖与函数长度。"""
import ast
import json
from importlib.util import resolve_name
from pathlib import Path


def scan(root: Path) -> dict:
    modules = {}
    lines = 0
    functions = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root.parent).with_suffix("").parts
        package = parts[:-1]
        name = ".".join(package if parts[-1] == "__init__" else parts)
        source = path.read_text(encoding="utf-8")
        lines += len(source.splitlines())
        tree = ast.parse(source, filename=str(path))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), ".".join(package))
                imports.add(base)
                imports.update(f"{base}.{alias.name}" for alias in node.names)
        modules[name] = imports
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions[f"{name}.{node.name}"] = node.end_lineno - node.lineno + 1
    edges = {name: sorted((imports & modules.keys()) - {name, root.name})
             for name, imports in modules.items()}
    target = root.name + ".hub"
    return {
        "files": len(modules), "lines": lines,
        "hub_importers": sorted(name for name, deps in edges.items() if target in deps),
        "hub_functions": sum(key.rpartition(".")[0] == target for key in functions),
        "large_functions": {key: size for key, size in functions.items() if size > 80},
        "imports": edges,
    }


if __name__ == "__main__":
    print(json.dumps(scan(Path(__file__).resolve().parents[1] / "agent_hub"), indent=2))
