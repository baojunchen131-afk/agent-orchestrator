from scripts.plan2_baseline import scan


def test_import_map_includes_nested_local_imports_and_aliases(tmp_path):
    pkg = tmp_path / "demo"
    sub = pkg / "tasks"
    sub.mkdir(parents=True)
    (pkg / "__init__.py").touch()
    (pkg / "hub.py").write_text("def start(): pass\n")
    (sub / "__init__.py").write_text("from .. import hub as api\n")
    (sub / "reader.py").write_text("def load():\n    from ..hub import start\n    import demo.hub\n")
    (pkg / "other.py").write_text("from third_party import hub\n")
    result = scan(pkg)
    assert result["files"] == 5
    assert result["hub_importers"] == ["demo.tasks", "demo.tasks.reader"]
    assert result["imports"]["demo.tasks.reader"] == ["demo.hub"]
    assert result["imports"]["demo.other"] == []
    assert result["hub_functions"] == 1
