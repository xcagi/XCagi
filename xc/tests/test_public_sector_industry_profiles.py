"""Public-sector profile registration and honest delivery boundaries."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.mod_sdk.industry_baseline import build_industry_baseline_plan, build_onboarding_industry_catalog
from app.mod_sdk.industry_mod_aliases import canonical_mod_id_for_industry
from app.mod_sdk.industry_seed import industry_mod_id_for, open_industry_seed_mod_ids, resolve_industry_or_mod_id
from app.mod_sdk.mod_source_paths import mod_source_dir

ROOT = Path(__file__).resolve().parents[1]
ERP = "xcagi-erp-domain-bridge"
PROFILES = [
    ("政府事业", "government-public-service-industry"),
    ("社会组织", "association-social-organization-industry"),
    ("园区运营", "industrial-park-services-industry"),
    ("公用设施", "public-facility-operations-industry"),
]


@pytest.mark.parametrize("industry, mod_id", PROFILES)
def test_profile_discovery_and_existing_industry_identity(industry, mod_id):
    catalog = build_onboarding_industry_catalog()
    assert len(catalog["company_industry_ids"]) == 63
    row = next(r for r in catalog["open_packages"] if r["industry_id"] == industry)
    assert row["selectable"] and row["mod_id"] == mod_id
    assert industry_mod_id_for(industry) == mod_id
    assert canonical_mod_id_for_industry(industry) == mod_id
    assert mod_id in open_industry_seed_mod_ids()
    assert resolve_industry_or_mod_id(mod_id) == (industry, mod_id)
    plan = build_industry_baseline_plan(industry, installed_mod_ids=[], entitled_mod_ids=set())
    assert plan["industry_package_mod_ids"] == [mod_id]
    assert ERP in plan["required_mod_ids"]
    assert not plan["capability_mod_ids"]
    path = mod_source_dir(mod_id, repo_root=ROOT)
    assert path is not None
    meta = parse_manifest(str(path))
    assert meta is not None and meta.industry["id"] == industry
    assert validate_dependencies(meta, [ERP])
    assert not validate_dependencies(meta, [])
    assert meta.backend_entry == "blueprints"
    assert [item["path"] for item in meta.frontend_menu] == [f"/mod/{mod_id}/workspace"]
    assert (path / "backend/blueprints.py").is_file() and (path / "frontend/routes.js").is_file()
    assert validate_industry_manifest(path / "manifest.json") == []


@pytest.mark.parametrize("industry, mod_id", PROFILES)
def test_specialist_requirements_are_not_claimed_as_implemented(industry, mod_id, tmp_path):
    path = ROOT / "mods" / "industry" / mod_id / "manifest.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    modules = raw["industry"]["specialist_module_requirements"]
    assert len(modules) == len({m["id"] for m in modules}) == 4
    assert all(m["status"] == "not_implemented" for m in modules)
    for change in ("backend", "menu", "implemented"):
        invalid = copy.deepcopy(raw)
        if change == "backend":
            invalid["backend"] = {"entry": "fake"}
        elif change == "menu":
            invalid["frontend"]["menu"] = [{"label": "fake"}]
        else:
            invalid["industry"]["specialist_module_requirements"][0]["status"] = "implemented"
        target = tmp_path / "manifest.json"
        target.write_text(json.dumps(invalid, ensure_ascii=False), encoding="utf-8")
        assert validate_industry_manifest(target, require_baseline=False)
