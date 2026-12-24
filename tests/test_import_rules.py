"""D3：基于 AST 的依赖检查，覆盖相对导入和函数内导入。允许列表以 A0 快照为起点，只能收紧。

- 直接导入入口（hub、runner、server、web）的生产模块不得新增；
- 分层包（agents、tasks、orchestration、execution、infrastructure）和 errors 不导入入口；
- 不得出现新的导入环成员；
- 只有任务仓库能写 meta.json、result.json。
迁走一个反向依赖后，把它从下面的列表删除。
"""
import ast
from pathlib import Path

from scripts.plan2_baseline import scan

ROOT = Path(__file__).resolve().parents[1]

PACKAGE = ROOT / "agent_hub"
ENTRY = {f"agent_hub.{n}" for n in ("hub", "runner", "server", "web")}
LAYERS = ("agent_hub.agents", "agent_hub.tasks", "agent_hub.orchestration", "agent_hub.execution",
          "agent_hub.infrastructure", "agent_hub.errors")

# A0 快照（docs/plan2-baseline.json）有 20 个，D3 时为下列 18 个。
HUB_IMPORTERS = {
    "agent_hub.changes", "agent_hub.checkpoints", "agent_hub.codex_recovery", "agent_hub.dependencies",
    "agent_hub.feedback", "agent_hub.intervention", "agent_hub.live_decisions", "agent_hub.main_detail",
    "agent_hub.main_tasks", "agent_hub.manual", "agent_hub.plan", "agent_hub.recovery", "agent_hub.runner",
    "agent_hub.scheduler", "agent_hub.server", "agent_hub.takeover", "agent_hub.web", "agent_hub.worker_fallback",
}
ENTRY_IMPORTERS = {  # 导入 runner、server、web 的模块
    "agent_hub.runner": {"agent_hub.hub"},
    "agent_hub.server": set(),
    "agent_hub.web": set(),
}


def _graph():
    data = scan(PACKAGE)
    return data, {name: set(deps) for name, deps in data["imports"].items()}


def _cycles(graph):
    """强连通分量（迭代实现）：返回参与导入环的模块集合。"""
    index, low, on, stack, out = {}, {}, set(), [], set()
    counter = 0
    for root in graph:
        if root in index:
            continue
        work = [(root, iter(graph.get(root, ())))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on.add(root)
        while work:
            v, children = work[-1]
            advanced = False
            for w in children:
                if w not in graph:
                    continue
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(graph.get(w, ()))))
                    advanced = True
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    out.update(comp)
    return out


def test_hub_importers_only_shrink():
    data, _ = _graph()
    assert set(data["hub_importers"]) <= HUB_IMPORTERS, sorted(set(data["hub_importers"]) - HUB_IMPORTERS)


def test_entry_importers_only_shrink():
    _, graph = _graph()
    for entry, allowed in ENTRY_IMPORTERS.items():
        users = {name for name, deps in graph.items() if entry in deps and name != entry}
        assert users <= allowed, (entry, sorted(users - allowed))


def test_layers_do_not_import_entrypoints():
    _, graph = _graph()
    for name, deps in graph.items():
        if name.startswith(LAYERS):
            assert not deps & ENTRY, (name, sorted(deps & ENTRY))


def _top_level(body):
    """模块顶层语句，包括顶层 try、if、with 块中的语句（导入时同样会执行），不进入函数和类。"""
    for node in body:
        yield node
        if isinstance(node, (ast.Try, ast.If, ast.With)):
            for field in ("body", "orelse", "finalbody", "handlers"):
                for child in getattr(node, field, []) or []:
                    yield from _top_level(child.body if isinstance(child, ast.ExceptHandler) else [child])


def _module_level_graph():
    """只看模块顶层的导入（导入时就会执行的依赖）。"""
    from importlib.util import resolve_name
    graph = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = path.relative_to(ROOT).with_suffix("").parts
        package = parts[:-1]
        name = ".".join(package if parts[-1] == "__init__" else parts)
        deps = set()
        for node in _top_level(ast.parse(path.read_text(encoding="utf-8")).body):
            if isinstance(node, ast.Import):
                deps.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), ".".join(package))
                deps.add(base)
                deps.update(f"{base}.{a.name}" for a in node.names)
        graph[name] = deps
    return {name: {d for d in deps if d in graph and d != name} for name, deps in graph.items()}


def test_no_import_time_cycles():
    """模块顶层导入不得成环（导入时的环会在启动时失败或拿到半初始化的模块）。"""
    assert _cycles(_module_level_graph()) == set()


# 计入函数内延迟导入后，D3 时有 49 个模块处在同一个导入环里：入口模块与业务模块互相引用，
# config 在加载时经 Codex 适配器导入 agents，各处又延迟导入 config。这些环不在导入时触发。
# 只能从集合中删除；新模块加入环（即使同时有模块退出）说明出现了新的反向依赖。
LAZY_CYCLE_MEMBERS = {
    "agent_hub.agents", "agent_hub.agents.bailian", "agent_hub.agents.base", "agent_hub.agents.codex",
    "agent_hub.agents.common", "agent_hub.agents.dsh", "agent_hub.agents.kiro", "agent_hub.agents.registry",
    "agent_hub.agents.workbuddy", "agent_hub.bailian", "agent_hub.budgets", "agent_hub.changes",
    "agent_hub.checkpoints", "agent_hub.codex", "agent_hub.codex_recovery", "agent_hub.config",
    "agent_hub.dependencies", "agent_hub.errors", "agent_hub.execution.finish",
    "agent_hub.execution.supervisor", "agent_hub.feedback", "agent_hub.hub", "agent_hub.intervention",
    "agent_hub.live_decisions", "agent_hub.main_detail", "agent_hub.main_tasks", "agent_hub.manual",
    "agent_hub.models", "agent_hub.orchestration.dispatch", "agent_hub.orchestration.launch",
    "agent_hub.patrol", "agent_hub.plan", "agent_hub.preferences", "agent_hub.recovery", "agent_hub.routing",
    "agent_hub.runner", "agent_hub.runner_guard", "agent_hub.scheduler", "agent_hub.stages",
    "agent_hub.takeover", "agent_hub.tasks.ownership", "agent_hub.tasks.query", "agent_hub.tasks.repository",
    "agent_hub.tasks.states", "agent_hub.template_stats", "agent_hub.timeline", "agent_hub.timeout_recovery",
    "agent_hub.worker_fallback", "agent_hub.workers",
}


def test_lazy_cycle_membership_only_shrinks():
    _, graph = _graph()
    members = _cycles(graph)
    assert members <= LAZY_CYCLE_MEMBERS, sorted(members - LAZY_CYCLE_MEMBERS)


RECORDS = {"meta.json", "result.json"}
WRITE_METHODS = {"write_text", "write_bytes"}
WRITE_FUNCS = {"atomic_write", "write_json", "_atomic_write", "_write"}
MOVE_FUNCS = {"copy", "copy2", "copyfile", "move", "replace", "rename"}  # shutil 与 os：目标在第二个参数


def _refers(node, tainted):
    """表达式里是否出现任务记录文件名，或引用了保存这些路径的变量。"""
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and n.value in RECORDS:
            return True
        if isinstance(n, ast.Name) and n.id in tainted:
            return True
    return False


def _writes_record(path: Path):
    """找出直接写 meta.json、result.json 的调用：包括先把路径存进变量、open 的写模式、复制或改名到这些文件。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tainted = set()
    for node in ast.walk(tree):  # 路径变量（同一文件内按名字近似追踪）
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and _refers(node.value, ()):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            tainted.update(t.id for t in targets if isinstance(t, ast.Name))
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if name in WRITE_METHODS and isinstance(func, ast.Attribute):
            target = func.value
        elif name == "open":
            mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
            if isinstance(func, ast.Attribute):  # Path.open(mode)
                mode = node.args[0] if node.args else mode
            if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str) and set(mode.value) & set("wax+")):
                continue
            target = func.value if isinstance(func, ast.Attribute) else (node.args[0] if node.args else None)
        elif name in WRITE_FUNCS:
            target = node.args[0] if node.args else None
        elif name in MOVE_FUNCS:
            target = node.args[1] if len(node.args) > 1 else None
        else:
            continue
        if target is not None and _refers(target, tainted):
            hits.append(node.lineno)
    return sorted(hits)


def test_only_repository_writes_task_records():
    offenders = {}
    for path in PACKAGE.rglob("*.py"):
        if path == PACKAGE / "tasks" / "repository.py":
            continue
        hits = _writes_record(path)
        if hits:
            offenders[str(path.relative_to(ROOT))] = hits
    assert offenders == {}, offenders


def test_checkers_detect_violations(tmp_path):
    """检查器自身：能发现环和直接写任务记录。"""
    assert _cycles({"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}) == {"a", "b", "c"}
    sample = tmp_path / "bad.py"
    sample.write_text('import os, shutil\n'
                      'def f(d, src):\n'
                      '    (d / "result.json").write_text("{}")\n'
                      '    atomic_write(d / "meta.json", "{}")\n'
                      '    open(d / "result.json", "w").close()\n'
                      '    (d / "result.json").read_text()\n'
                      '    rf = d / "result.json"\n'
                      '    rf.write_text("{}")\n'
                      '    rf.open("r+").close()\n'
                      '    shutil.copy(src, d / "meta.json")\n'
                      '    os.replace(src, rf)\n'
                      '    open(d / "other.json", "w").write(str({"meta.json": 1}))\n'
                      '    json_text = rf.read_text()\n', encoding="utf-8")
    assert _writes_record(sample) == [3, 4, 5, 8, 9, 10, 11]
