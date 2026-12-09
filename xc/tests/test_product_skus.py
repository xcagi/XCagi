from __future__ import annotations

import pytest

from app.mod_sdk.erp_domain_compat import ERP_DOMAIN_BRIDGE_MOD_ID
from app.mod_sdk.host_profile import bundled_mod_ids_for_profile_sku
from app.mod_sdk.product_skus import (
    ENTERPRISE_HOST_MOD_IDS,
    PERSONAL_HOST_MOD_IDS,
    assert_bootstrap_edition_allowed,
    assert_mod_allowed_for_sku,
    bundled_mod_ids_for_sku,
    is_mod_blocked_for_sku,
)


def test_enterprise_includes_erp():
    assert ERP_DOMAIN_BRIDGE_MOD_ID in ENTERPRISE_HOST_MOD_IDS


def test_kellai_is_a_bundled_product_module_visible_in_the_market():
    from pathlib import Path

    from app.infrastructure.mods.manifest import parse_manifest
    from app.mod_sdk.host_foundation import is_infrastructure_mod_hidden_from_store

    assert "kellai" in ENTERPRISE_HOST_MOD_IDS
    assert not is_infrastructure_mod_hidden_from_store("kellai")
    source = Path(__file__).resolve().parents[1] / "mods" / "tools" / "kellai"
    metadata = parse_manifest(str(source))
    assert metadata is not None and metadata.id == "kellai"
    assert metadata.frontend_menu[0]["path"] == "/kellai"
    assert metadata.backend_entry == ""


@pytest.mark.parametrize("shell", ["bash", "powershell"])
def test_staged_kellai_contains_the_physical_route_and_view(tmp_path, shell):
    import json
    import shutil
    import subprocess
    from pathlib import Path

    from app.mod_sdk.client_private_mods import CUSTOMER_PRIVATE_MOD_IDS
    from scripts.dev.mods_ssot import find_source_dir, list_mod_ids

    exe = (
        shutil.which("pwsh") or shutil.which("powershell")
        if shell == "powershell"
        else shutil.which("bash")
    )
    if not exe:
        pytest.skip(f"{shell} unavailable")
    root = Path(__file__).resolve().parents[1]
    assert list_mod_ids(root / "mods").count("kellai") == 1
    # Stage in an isolated copy. The script recreates its build output.
    for path in ("scripts/package", "config/host_profiles", "mods"):
        shutil.copytree(root / path, tmp_path / path)
    (tmp_path / "app").mkdir()
    shutil.copy(root / "app/mod_source_layout.py", tmp_path / "app")
    fixture_mods = tmp_path / "mods"
    for mod_id, layer in (
        ("xcagi-planner-excel-tools", "foundation"),
        ("attendance-industry", "system"),
        ("kellai", "custom"),
    ):
        source = find_source_dir(mod_id)
        assert source is not None
        target = fixture_mods / layer / mod_id
        target.parent.mkdir(exist_ok=True)
        (tmp_path / source.relative_to(root)).rename(target)
    # The old editable directory can survive a move with untracked bytecode.
    (fixture_mods / "industry/kellai/__pycache__").mkdir(parents=True)
    profile = tmp_path / "config/host_profiles/enterprise.json"
    config = json.loads(profile.read_text())
    configured = set(config["package_stage_ids"])
    config["package_stage_ids"].extend(sorted(CUSTOMER_PRIVATE_MOD_IDS))
    profile.write_text(json.dumps(config))
    scripts = tmp_path / "scripts/package"
    args = (
        [exe, "-NoProfile", "-File", str(scripts / "stage-bundled-mods.ps1"), "enterprise"]
        if shell == "powershell"
        else [exe, str(scripts / "stage-bundled-mods.sh"), "enterprise"]
    )
    subprocess.run(args, check=True)
    staged_root = tmp_path / "build/staged-mods-enterprise"
    assert {entry.name for entry in staged_root.iterdir()} == configured | {"_employees"}
    source = find_source_dir("kellai")
    assert source is not None
    staged = tmp_path / "build/staged-mods-enterprise/kellai/frontend"
    for path in ("routes.js", "views/KellaiView.vue"):
        assert (staged / path).read_bytes() == (source / "frontend" / path).read_bytes()
    assert "/mod/kellai/workspace" in (staged / "routes.js").read_text(encoding="utf-8")
    assert 'aria-label="客来来"' in (staged / "views/KellaiView.vue").read_text(encoding="utf-8")


def test_personal_blocks_erp(monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    assert is_mod_blocked_for_sku(ERP_DOMAIN_BRIDGE_MOD_ID)
    with pytest.raises(PermissionError):
        assert_mod_allowed_for_sku(ERP_DOMAIN_BRIDGE_MOD_ID)


def test_enterprise_allows_erp(monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    assert not is_mod_blocked_for_sku(ERP_DOMAIN_BRIDGE_MOD_ID)


def test_bootstrap_edition_blocked_for_personal(monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    with pytest.raises(PermissionError):
        assert_bootstrap_edition_allowed("generic")
    with pytest.raises(PermissionError):
        assert_bootstrap_edition_allowed("full")


def test_bundled_mod_ids_for_sku(monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    assert bundled_mod_ids_for_sku() == PERSONAL_HOST_MOD_IDS
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    assert ERP_DOMAIN_BRIDGE_MOD_ID in bundled_mod_ids_for_sku()


@pytest.mark.parametrize(
    ("sku", "constant_ids"),
    [
        ("personal", PERSONAL_HOST_MOD_IDS),
        ("enterprise", ENTERPRISE_HOST_MOD_IDS),
    ],
)
def test_sku_constants_follow_host_profiles(sku, constant_ids):
    assert constant_ids == bundled_mod_ids_for_profile_sku(sku)


def test_legacy_flat_exports_regenerate_and_detect_drift(tmp_path):
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    from scripts.dev.mods_ssot import ON_DEMAND_EXPORT_MODS, find_source_dir

    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "scripts/dev/mods_ssot.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(root / "scripts/dev/mods_ssot.py", script)
    sources = {}
    for mod_id in sorted(ON_DEMAND_EXPORT_MODS):
        source = find_source_dir(mod_id)
        assert source is not None, mod_id
        staged = tmp_path / source.relative_to(root)
        shutil.copytree(source, staged)
        sources[mod_id] = staged

    def run(*args):
        return subprocess.run([sys.executable, str(script), *args], capture_output=True)

    output = tmp_path / "XCAGI/mods"
    assert run("check").returncode == 0
    assert not output.exists()
    cache = output / "attendance-industry/backend/__pycache__"
    cache.mkdir(parents=True)
    (cache / "management_routes.pyc").write_bytes(b"old bytecode")
    assert run("check").returncode == 0
    (cache.parent / "management_routes.py").write_text("partial export")
    assert run("check").returncode == 1
    assert run("sync").returncode == 0
    assert run("check").returncode == 0
    for mod_id, source in sources.items():
        assert (output / mod_id / "manifest.json").read_bytes() == (
            source / "manifest.json"
        ).read_bytes()
    (output / "attendance-industry/frontend/routes.js").write_text("stale")
    assert run("check").returncode == 1
    assert run("sync", "--mod", "attendance-industry").returncode == 0
    assert run("check").returncode == 0
    shutil.rmtree(tmp_path / "mods/system/attendance-industry")
    assert run("check").returncode == 1


def test_legacy_export_without_roster_reserves_only_store_employee_sources(tmp_path):
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "scripts/dev/mods_ssot.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(root / "scripts/dev/mods_ssot.py", script)
    import json

    for source in ("employees/store-auditor", "employees/office-worker", "tools/store-receipt"):
        directory = tmp_path / "mods" / source
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(json.dumps({"id": directory.name}), encoding="utf-8")

    def run(*args):
        return subprocess.run([sys.executable, str(script), *args], capture_output=True)

    output = tmp_path / "XCAGI/mods"
    assert run("sync").returncode == 0
    assert {entry.name for entry in output.iterdir()} == {"office-worker", "store-receipt"}
    assert run("check", "--mod", "store-auditor").returncode == 0
    assert run("sync", "--mod", "store-auditor").returncode != 0
    assert not (output / "store-auditor").exists()
    (output / "store-auditor").mkdir()
    assert run("check", "--mod", "store-auditor").returncode != 0


@pytest.mark.parametrize(
    ("second_path", "second_manifest"),
    [
        ("widget", '{"id":"widget"}'),
        ("custom/widget", '{"id":"widget"}'),
        ("custom/alias", '{"id":"widget"}'),
        ("custom/alias", '{}'),
    ],
)
def test_mod_identity_conflict_stops_export_before_any_write(tmp_path, second_path, second_manifest):
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = tmp_path / "scripts/dev/mods_ssot.py"
    script.parent.mkdir(parents=True)
    shutil.copyfile(root / "scripts/dev/mods_ssot.py", script)
    for location, manifest in [("system/widget", '{"id":"widget"}'), (second_path, second_manifest)]:
        source = tmp_path / "mods" / location
        source.mkdir(parents=True)
        (source / "manifest.json").write_text(manifest, encoding="utf-8")
    output = tmp_path / "XCAGI/mods/widget"
    output.mkdir(parents=True)
    previous = output / "original.txt"
    previous.write_bytes(b"previous export")
    for args in [("check", "--mod", "widget"), ("sync", "--prune"), ("sync", "--mod", "widget")]:
        result = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True)
        assert result.returncode == 1
        assert second_path in result.stderr and "Traceback" not in result.stderr
        assert list(output.iterdir()) == [previous]
        assert previous.read_bytes() == b"previous export"


def test_optional_market_packages_cannot_be_copied_into_the_flat_host_export(tmp_path):
    from scripts.dev.mods_ssot import compare_mod, sync_mod

    for mid in ("xcagi-bi", "xcagi-crm", "xcagi-crm-after-sales", "xcagi-crm-sales-planning", "xcagi-mes"):
        assert compare_mod(mid, export_root=tmp_path) == []
        with pytest.raises(SystemExit, match="不允许导出"):
            sync_mod(mid, dry_run=True, prune=False, export_root=tmp_path)
        (tmp_path / mid).mkdir()
        assert compare_mod(mid, export_root=tmp_path)


def test_mes_requires_a_compatible_host_and_explicit_installation(monkeypatch):
    from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
    from app.mod_sdk import mes_workspace
    from app.mod_sdk.host_profile import get_protected_client_mod_ids
    from app.mod_sdk.industry_baseline import (
        build_industry_baseline_plan,
        is_new_industry_choice_allowed,
    )
    from app.mod_sdk.industry_seed import open_industry_seed_mod_ids, seed_industry_mod
    from scripts.dev.mods_ssot import find_source_dir

    mid = "xcagi-mes"
    assert mid in get_protected_client_mod_ids()
    assert not is_new_industry_choice_allowed(mid, None)
    assert mid not in build_industry_baseline_plan("制造业")["required_mod_ids"]
    assert mid not in open_industry_seed_mod_ids()
    assert not seed_industry_mod(mid)["success"]

    source = find_source_dir(mid)
    assert source is not None
    metadata = parse_manifest(str(source))
    assert metadata is not None and metadata.dependencies["host:mes-workspace"] == "==1"
    assert validate_dependencies(metadata, [])
    monkeypatch.setattr(mes_workspace, "MES_WORKSPACE_API_VERSION", 2)
    assert not validate_dependencies(metadata, ["host:mes-workspace"])
    monkeypatch.delattr(mes_workspace, "MES_WORKSPACE_API_VERSION")
    assert not validate_dependencies(metadata, ["host:mes-workspace"])


def test_business_mod_sources_have_one_classified_editable_directory():
    from pathlib import Path

    from app.mod_sdk.client_private_mods import CUSTOMER_PRIVATE_MOD_IDS
    from scripts.dev.mods_ssot import find_source_dir, list_mod_ids

    root = Path(__file__).resolve().parents[1] / "mods"
    systems = {
        "attendance-industry", "xcagi-bi", "xcagi-crm", "xcagi-crm-after-sales",
        "xcagi-crm-sales-planning", "xcagi-fms", "xcagi-hrm", "xcagi-mes",
        "xcagi-oa", "xcagi-pms", "xcagi-qms", "xcagi-scm", "xcagi-tms", "xcagi-wms",
    }
    ids = list_mod_ids(root)
    assert len(ids) == len(set(ids))
    for layer, members in (("system", systems), ("custom", CUSTOMER_PRIVATE_MOD_IDS)):
        for mod_id in members:
            assert find_source_dir(mod_id) == root / layer / mod_id
            assert not (root / mod_id / "manifest.json").exists()
