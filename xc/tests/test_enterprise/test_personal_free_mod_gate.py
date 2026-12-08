"""P011: no business Mod installation for free SKU or personal plan."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.enterprise import mod_entitlements as entitlements
from app.infrastructure.mods.mod_manager import ModManager
from app.mod_sdk import product_skus
from app.mod_sdk.industry_seed import seed_industry_mod


@pytest.mark.parametrize("sku, personal_plan", [("personal", False), ("enterprise", True)])
def test_denied_before_package_or_industry_seed_mutates_disk(monkeypatch, tmp_path, sku, personal_plan):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", sku)
    root = tmp_path / "mods"
    manager = ModManager(mods_root=str(root))
    ports = Mock()
    package_ops = manager._packages()
    monkeypatch.setattr(package_ops, "_ports", ports)
    monkeypatch.setattr(manager, "_packages", lambda: package_ops)
    before = sorted(root.rglob("*"))
    with entitlements.request_entitlement_scope(personal_plan=personal_plan):
        assert entitlements.personal_mod_install_blocked()
        for activate in (True, False):
            ok, reason, metadata = manager.install_mod_package("never-read.xcmod", activate=activate)
            assert not ok and metadata is None and reason == entitlements.PERSONAL_MOD_INSTALL_DENIED
        ok, reason, metadata = manager.update_mod("xcagi-mes", "never-read.xcmod")
        assert not ok and metadata is None and reason == entitlements.PERSONAL_MOD_INSTALL_DENIED
        result = seed_industry_mod("xcagi-mes")
        assert result["success"] is False and result["status"] == "personal_mod_denied"
    assert sorted(root.rglob("*")) == before
    assert ports.mock_calls == []


@pytest.mark.parametrize("mod_id", ["xcagi-mes", "xcagi-bi", "kellai", "arbitrary-new-mod"])
def test_free_sku_blocks_optional_mods(monkeypatch, mod_id):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    with entitlements.request_entitlement_scope():
        assert product_skus.is_mod_blocked_for_sku(mod_id)
        assert not entitlements.is_mod_visible_for_enterprise(mod_id)
        with pytest.raises(PermissionError):
            product_skus.assert_mod_allowed_for_sku(mod_id)


def test_prebundled_personal_host_and_paid_scope_remain_distinct(monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    for mid in product_skus.bundled_mod_ids_for_sku("personal"):
        if mid not in product_skus.blocked_mod_ids_for_sku("personal"):
            assert not product_skus.is_mod_blocked_for_sku(mid)
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    with entitlements.request_entitlement_scope(personal_plan=True):
        assert entitlements.personal_mod_install_blocked()
        assert not entitlements.is_mod_visible_for_enterprise("xcagi-mes")
    with entitlements.request_entitlement_scope():
        assert not entitlements.personal_mod_install_blocked()
        assert not product_skus.is_mod_blocked_for_sku("xcagi-mes")


@pytest.mark.parametrize("fields", [
    {"tier": "personal"},
    {"account_tier": "personal"},
    {"account_license_plan_id": "saas-personal-free"},
])
def test_authoritative_free_account_markers(fields):
    assert entitlements._user_has_personal_plan(SimpleNamespace(**fields))
    assert not entitlements._user_has_personal_plan(
        SimpleNamespace(tier="enterprise", account_tier="normal", account_license_plan_id="saas-trial-30")
    )
