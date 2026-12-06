"""触点/授权类 AI 员工：商店上架与 bridge 侧栏解耦。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.mod_sdk import aux_employee_store, host_foundation
from app.mod_sdk.host_foundation import (
    inject_aux_employee_pack_rows,
    is_aux_employee_pack_mod_id,
    is_infrastructure_mod_hidden_from_store,
    read_aux_employee_pack_manifest,
)
from app.mod_sdk.mod_source_paths import mod_source_dir

REPO = Path(__file__).resolve().parents[1]
MODS = REPO / "mods"


def test_lan_bridge_manifest_menu_points_to_lan_gate() -> None:
    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-lan-license-bridge")
    mod_dir = mod_source_dir("xcagi-lan-license-bridge") or (MODS / "xcagi-lan-license-bridge")
    raw = json.loads((mod_dir / "manifest.json").read_text(encoding="utf-8"))
    menu = raw.get("frontend", {}).get("menu") or []
    assert len(menu) >= 1
    assert menu[0].get("path", "").endswith("/lan-gate")


def test_lan_gate_ai_employee_manifest_and_store_row() -> None:
    if mod_source_dir("lan-gate-ai-employee") is None:
        pytest.skip(
            "physical aux employee pack 'lan-gate-ai-employee' not present in this checkout"
        )
    assert is_aux_employee_pack_mod_id("lan-gate-ai-employee")
    m = read_aux_employee_pack_manifest("lan-gate-ai-employee")
    assert m is not None
    assert m.get("frontend", {}).get("pro_entry_path") == "/lan-gate"
    assert not is_infrastructure_mod_hidden_from_store("lan-gate-ai-employee")
    assert is_infrastructure_mod_hidden_from_store("xcagi-lan-license-bridge")

    available: list[dict] = []
    inject_aux_employee_pack_rows(available, set())
    ids = {r["id"] for r in available}
    assert "lan-gate-ai-employee" in ids
    row = next(r for r in available if r["id"] == "lan-gate-ai-employee")
    assert row.get("store_collection") == "workflow_employee"


@pytest.mark.parametrize("store", [host_foundation, aux_employee_store])
def test_catalog_row_uses_one_seed_manifest_snapshot(tmp_path, monkeypatch, store):
    pack_id = "lan-gate-ai-employee"
    manifest_path = tmp_path / "employees" / pack_id / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({"id": pack_id, "version": "2.0"}), encoding="utf-8")
    monkeypatch.setattr(store, "_repo_mod_seed_dirs", lambda: [tmp_path])
    read_text = Path.read_text
    reads = []

    def read_and_update(path, *args, **kwargs):
        body = read_text(path, *args, **kwargs)
        if path == manifest_path:
            reads.append(path)
            path.write_text(json.dumps({"id": pack_id, "version": "3.0"}), encoding="utf-8")
        return body

    monkeypatch.setattr(Path, "read_text", read_and_update)
    available = []
    store.inject_aux_employee_pack_rows(available, {pack_id})
    assert [(row["version"], row["is_installed"]) for row in available] == [("2.0", True)]
    assert reads == [manifest_path]


def test_host_and_incremental_store_keep_seed_root_and_existing_row_policies(tmp_path, monkeypatch):
    pack_id = "lan-gate-ai-employee"
    extra = tmp_path / "custom"
    deployed = tmp_path / "deployed" / "mods"
    extra.mkdir()
    deployed.mkdir(parents=True)
    monkeypatch.setenv("XCAGI_MODS_ROOT", str(extra))
    monkeypatch.setenv("XCAGI_ROOT", str(deployed.parent))
    host_roots = host_foundation._repo_mod_seed_dirs()
    incremental_roots = aux_employee_store._repo_mod_seed_dirs()
    assert deployed in host_roots and extra not in host_roots
    assert incremental_roots.index(extra) < incremental_roots.index(deployed)
    assert [root for root in incremental_roots if root != extra] == host_roots

    manifest_path = deployed / pack_id / "manifest.json"
    manifest_path.parent.mkdir()
    manifest_path.write_text(json.dumps({"id": pack_id, "name": "Local"}), encoding="utf-8")
    remote = {"id": pack_id, "name": "Remote", "is_installed": True}
    for store, expected_name in [(host_foundation, "Remote"), (aux_employee_store, "Local")]:
        monkeypatch.setattr(store, "_repo_mod_seed_dirs", lambda: [deployed])
        rows = [remote.copy()]
        store.inject_aux_employee_pack_rows(rows, set())
        assert [(row["id"], row["name"], row["is_installed"]) for row in rows] == [
            (pack_id, expected_name, True)
        ]


@pytest.mark.parametrize("store", [host_foundation, aux_employee_store])
def test_undecodable_seed_is_skipped_before_next_catalog_source(tmp_path, monkeypatch, store):
    pack_id = "lan-gate-ai-employee"
    broken = tmp_path / "first"
    fallback = tmp_path / "next"
    for root in (broken, fallback):
        (root / "employees" / pack_id).mkdir(parents=True)
    (broken / "employees" / pack_id / "manifest.json").write_bytes(b"\xff")
    monkeypatch.setattr(store, "_repo_mod_seed_dirs", lambda: [broken, fallback])

    available = []
    store.inject_aux_employee_pack_rows(available, set())
    assert available == []

    (fallback / "employees" / pack_id / "manifest.json").write_text(
        json.dumps({"id": pack_id, "version": "2.1"}), encoding="utf-8"
    )
    store.inject_aux_employee_pack_rows(available, set())
    assert [(row["id"], row["version"]) for row in available] == [(pack_id, "2.1")]
