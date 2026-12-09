"""Installed manifests may still list members from the previous management roster."""

import json

import pytest

from app.infrastructure.mods.employee_registry import EmployeeRegistry
from app.infrastructure.mods.management.views import metadata_to_api_dict
from app.infrastructure.mods.manifest import ModMetadata
from app.mod_sdk.host_profile import scan_workflow_employee_catalog_from_mods
from app.shell.xcagi_mods_discover import read_manifest_dicts


RETIRED = " ARTIFACT-GENERATOR "
MARKET = {"id": "store-artifact-generator", "label": "市场产物生成岗"}


@pytest.mark.parametrize(
    ("members", "single", "expected"),
    [
        ([{"id": RETIRED}, MARKET], RETIRED, [MARKET]),
        ([{"id": RETIRED}], MARKET["id"], []),
        ([], RETIRED, []),
        ([], MARKET["id"], [MARKET]),
    ],
)
def test_installed_pack_projects_only_current_seats(tmp_path, members, single, expected):
    pack = tmp_path / "_employees" / "previously-installed-pack"
    pack.mkdir(parents=True)
    manifest = {
        "id": pack.name,
        "artifact": "employee_pack",
        "employee": {"id": single, "label": MARKET["label"]},
        "workflow_employees": members,
    }
    (pack / "manifest.json").write_text(json.dumps(manifest))
    rows = EmployeeRegistry(str(tmp_path)).list_for_mods_api()
    row = next(row for row in rows if row["id"] == pack.name)
    assert row["workflow_employees"] == expected


def test_mod_metadata_and_disk_catalog_hide_the_same_retired_members(tmp_path, monkeypatch):
    pack = tmp_path / "workflow-kit"
    pack.mkdir()
    members = [{"id": RETIRED}, MARKET]
    manifest = {"id": pack.name, "name": pack.name, "version": "1", "workflow_employees": members}
    (pack / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setenv("XCAGI_MODS_DIR", str(tmp_path))
    monkeypatch.delenv("XCAGI_SINGLE_MOD_ID", raising=False)
    metadata = ModMetadata(
        id=pack.name, name=pack.name, version="1", mod_path=str(pack), workflow_employees=members
    )
    assert metadata_to_api_dict(metadata)["workflow_employees"] == [MARKET]
    retired_pack = tmp_path / "employees" / "artifact-generator"
    retired_pack.mkdir(parents=True)
    (retired_pack / "manifest.json").write_text(json.dumps({"id": "previously-renamed-pack"}))
    assert [(row["id"], row.get("workflow_employees")) for row in read_manifest_dicts()] == [
        (pack.name, [MARKET])
    ]
    assert metadata.workflow_employees == members


@pytest.mark.parametrize("use_fallback", [True, False])
def test_split_catalog_omits_retired_employee_and_keeps_store_variant(tmp_path, use_fallback):
    for suffix, seat in [("retired", RETIRED), ("market", MARKET["id"])]:
        pack = tmp_path / f"xcagi-workflow-employee-{suffix}"
        pack.mkdir()
        manifest = {"id": pack.name}
        if use_fallback:
            manifest["config"] = {"employee_id": seat}
        else:
            manifest["workflow_employees"] = [{"id": seat}]
        (pack / "manifest.json").write_text(json.dumps(manifest))
    catalog = scan_workflow_employee_catalog_from_mods(tmp_path)
    assert [row["employee_id"] for row in catalog["split_mod_entries"]] == [MARKET["id"]]
    assert catalog["default_employee_ids"] == [MARKET["id"]]
    assert catalog["default_mod_ids"] == ["xcagi-workflow-employee-market"]
