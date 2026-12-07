"""Let PyInstaller analyze the same Pregel module that the audited source loader executes."""

import ast
from pathlib import Path


def pre_find_module_path(api):
    from PyInstaller.config import CONF

    source = (
        Path(__file__).resolve().parents[4]
        / "packages/xcagi_langgraph_core/langgraph/pregel/main.py"
    )
    tree = ast.parse(source.read_text(encoding="utf-8"))
    parts = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(name, ast.Name) and name.id == "_parts" for name in node.targets)
    )
    build_dir = Path(CONF["workpath"]) / "xcagi-pregel"
    build_dir.mkdir(parents=True, exist_ok=True)
    body = "".join(source.with_name(name).read_text(encoding="utf-8") for name in parts)
    # Keep the facade's module docstring and path-based source ordering. Normal
    # PyInstaller analysis can now see the bytecode imports inside both pieces.
    compiled_source = f"{ast.get_docstring(tree)!r}\n{body}"
    (build_dir / "main.py").write_text(compiled_source, encoding="utf-8")
    api.search_dirs = [str(build_dir)]
