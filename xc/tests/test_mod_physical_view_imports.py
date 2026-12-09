"""宿主物理视图使用别名，独立 Vue 运行时的相对 import 限定在 Mod 内。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.mod_sdk.mod_source_paths import mod_source_dir
from scripts.dev.mods_ssot import list_mod_ids

REPO = Path(__file__).resolve().parents[1]
MODS_ROOT = REPO / "mods"

RELATIVE_IMPORT = re.compile(r"""from\s+['"](\.{1,2}/[^'"]+)['"]""")


def test_all_mod_physical_views_use_alias_imports():
    offenders: list[str] = []
    checked = 0
    for mod_id in list_mod_ids(MODS_ROOT):
        source = mod_source_dir(mod_id, repo_root=REPO)
        assert source is not None, f"Mod source cannot be resolved: {mod_id}"
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        runtime = manifest.get("frontend", {}).get("runtime") or {}
        standalone_vue = runtime.get("sdk_version") == 1 and runtime.get("compiler") == "vue"
        for vue in sorted((source / "frontend/views").glob("*.vue")):
            checked += 1
            text = vue.read_text(encoding="utf-8")
            imports = RELATIVE_IMPORT.findall(text)
            if standalone_vue:
                invalid = any(
                    not (vue.parent / name).resolve().is_relative_to(source.resolve())
                    for name in imports
                )
            else:
                invalid = any(name.startswith("../") for name in imports)
            if invalid:
                offenders.append(f"{mod_id}/{vue.name}")
    assert checked, "No physical Mod views were checked"
    assert offenders == [], f"relative parent imports: {offenders}"


@pytest.mark.parametrize("layer", ("", "system", "custom"))
def test_physical_view_guard_covers_source_layouts(tmp_path, monkeypatch, layer):
    mods = tmp_path / "mods"
    source = mods / layer / "fixture"
    views = source / "frontend/views"
    views.mkdir(parents=True)
    manifest = source / "manifest.json"
    manifest.write_text('{"id": "fixture"}', encoding="utf-8")
    view = views / "Fixture.vue"
    view.write_text("<script setup>import value from '../workspace.js'</script>")
    (source / "frontend/workspace.js").write_text("export default 1\n")
    monkeypatch.setitem(globals(), "REPO", tmp_path)
    monkeypatch.setitem(globals(), "MODS_ROOT", mods)
    with pytest.raises(AssertionError, match="relative parent imports"):
        test_all_mod_physical_views_use_alias_imports()

    manifest.write_text(
        json.dumps(
            {
                "id": "fixture",
                "frontend": {"runtime": {"sdk_version": 1, "compiler": "vue"}},
            }
        )
    )
    test_all_mod_physical_views_use_alias_imports()

    outside = tmp_path / "external.js"
    outside.write_text("export default 2\n")
    relative = "../" * len(views.relative_to(tmp_path).parts) + "external.js"
    view.write_text(f"<script setup>import value from '{relative}'</script>")
    with pytest.raises(AssertionError, match="relative parent imports"):
        test_all_mod_physical_views_use_alias_imports()

    (source / "frontend/linked.js").symlink_to(outside)
    view.write_text("<script setup>import value from '../linked.js'</script>")
    with pytest.raises(AssertionError, match="relative parent imports"):
        test_all_mod_physical_views_use_alias_imports()
