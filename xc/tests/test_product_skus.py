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


def test_staged_kellai_contains_the_physical_route_and_view(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path

    from scripts.dev.mods_ssot import find_source_dir, list_mod_ids

    root = Path(__file__).resolve().parents[1]
    assert list_mod_ids(root / "mods").count("kellai") == 1
    # Stage in an isolated copy. The script recreates its build output.
    for path in ("scripts/package", "config/host_profiles", "mods"):
        shutil.copytree(root / path, tmp_path / path)
    subprocess.run(
        ["bash", str(tmp_path / "scripts/package/stage-bundled-mods.sh"), "enterprise"],
        check=True,
    )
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
