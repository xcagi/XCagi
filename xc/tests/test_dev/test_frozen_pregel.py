"""The frozen graph module must keep the actual commands and dependency imports."""

import ast
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace


ROOT = Path(__file__).resolve().parents[2]


def test_frozen_graph_uses_the_audited_complete_module(tmp_path, monkeypatch):
    hooks = ROOT / "scripts/package/pyinstaller_hooks"
    assert 'hookspath=[str(ROOT / "scripts/package/pyinstaller_hooks")]' in (
        ROOT / "scripts/package/xcagi_backend.spec"
    ).read_text(encoding="utf-8")
    hook = runpy.run_path(str(hooks / "pre_find_module_path/hook-langgraph.pregel.main.py"))
    config = ModuleType("PyInstaller.config")
    config.CONF = {"workpath": str(tmp_path)}
    monkeypatch.setitem(sys.modules, "PyInstaller.config", config)
    api = SimpleNamespace(search_dirs=[])
    hook["pre_find_module_path"](api)
    generated = (Path(api.search_dirs[0]) / "main.py").read_text(encoding="utf-8")
    sources = ROOT / "packages/xcagi_langgraph_core/langgraph/pregel"
    expected = "".join(
        (sources / name).read_text(encoding="utf-8")
        for name in ("main_body_1.py", "main_body_2.py")
    )
    parsed = ast.parse(generated)
    assert ast.get_docstring(parsed) == ast.get_docstring(
        ast.parse((sources / "main.py").read_text(encoding="utf-8"))
    )
    assert ast.dump(ast.Module(parsed.body[1:], type_ignores=[])) == ast.dump(ast.parse(expected))
    assert compile(generated, "langgraph/pregel/main.py", "exec")
