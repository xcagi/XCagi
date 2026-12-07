"""Commerce industry profile contract; no claim of specialist module delivery."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.mod_sdk.industry_baseline import build_industry_baseline_plan, build_onboarding_industry_catalog
from app.mod_sdk.industry_mod_aliases import canonical_mod_id_for_industry
from app.mod_sdk.industry_seed import (
    industry_mod_id_for,
    install_industry_seed_with_fallback,
    open_industry_seed_mod_ids,
    resolve_industry_or_mod_id,
)
from app.mod_sdk.mod_source_paths import mod_source_dir

PROFILES = [
    ("批发", "wholesale-distribution-industry"),
    ("电商", "ecommerce-retail-industry"),
    ("连锁零售", "chain-retail-industry"),
    ("进出口", "import-export-industry"),
    ("供应链贸易", "supply-chain-trade-industry"),
    ("汽车流通", "automotive-sales-service-industry"),
    ("农产品流通", "agricultural-products-distribution-industry"),
    ("物流", "logistics-transport-industry"),
    ("仓储配送", "warehousing-distribution-industry"),
]
ROOT = Path(__file__).resolve().parents[1]
ERP = "xcagi-erp-domain-bridge"


@pytest.mark.parametrize("industry, mod_id", PROFILES)
def test_commerce_profile_registered_and_discoverable(industry, mod_id):
    assert industry_mod_id_for(industry) == mod_id
    assert canonical_mod_id_for_industry(industry) == mod_id
    assert mod_id in open_industry_seed_mod_ids()
    assert resolve_industry_or_mod_id(mod_id) == (industry, mod_id)
    path = mod_source_dir(mod_id, repo_root=ROOT)
    assert path is not None
    meta = parse_manifest(str(path))
    assert meta is not None and meta.id == mod_id
    assert meta.industry["id"] == industry
    assert validate_dependencies(meta, [ERP])
    assert not validate_dependencies(meta, [])
    assert meta.backend_entry == "industry_business"
    assert any(row["path"] == f"/mod/{mod_id}/handover" for row in meta.frontend_menu)
    catalog = build_onboarding_industry_catalog()
    assert any(row["industry_id"] == industry and row["mod_id"] == mod_id
               and row["selectable"] for row in catalog["open_packages"])
    preset = json.loads((ROOT / "config/industry_presets.json").read_text(encoding="utf-8"))
    assert preset["presets"][industry]["id"] == industry
    assert industry in preset["preset_ids"]


@pytest.mark.parametrize("industry, mod_id", PROFILES)
def test_only_erp_and_selected_profile_required(industry, mod_id):
    core = ["xcagi-planner-bridge", "xcagi-neuro-bus-bridge"]
    before = build_industry_baseline_plan(industry, installed_mod_ids=core, entitled_mod_ids=set())
    assert before["missing_required_mod_ids"] == [ERP]
    assert before["missing_initialization_profile_mod_ids"] == [mod_id]
    after = build_industry_baseline_plan(industry, installed_mod_ids=[*core, ERP, mod_id], entitled_mod_ids=set())
    assert after["baseline_ready"] and not after["missing_initialization_profile_mod_ids"]
    assert after["industry_package_mod_ids"] == [mod_id]
    assert not after["capability_mod_ids"]


@pytest.mark.asyncio
@pytest.mark.parametrize("industry, mod_id", PROFILES)
async def test_explicit_install_is_additive(industry, mod_id, monkeypatch):
    install = AsyncMock(return_value={"success": True})
    monkeypatch.setattr("app.mod_sdk.industry_seed._install_one_industry_seed_with_fallback", install)
    assert (await install_industry_seed_with_fallback(mod_id))["success"]
    install.assert_awaited_once_with(mod_id, deactivate_others=False)
