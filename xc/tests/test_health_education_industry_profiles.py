"""51–54 independent profiles; specialist business availability is not implied."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.infrastructure.mods.manifest import parse_manifest, validate_dependencies
from app.mod_sdk.industry_baseline import build_onboarding_industry_catalog, load_industry_baseline_document
from app.mod_sdk.industry_mod_aliases import canonical_mod_id_for_industry
from app.mod_sdk.industry_seed import industry_mod_id_for, industry_seed_mod_ids_for, open_industry_seed_mod_ids, resolve_industry_or_mod_id
from app.mod_sdk.mod_source_paths import mod_source_dir

ROOT = Path(__file__).resolve().parents[1]
ERP = "xcagi-erp-domain-bridge"
PROFILES = [
    ("医疗健康", "healthcare-service-industry", {"patients", "appointments", "health-service-records", "medical-compliance"}),
    ("教育", "education-training-industry", {"students", "courses", "teachers", "class-schedules", "academic-affairs"}),
    ("养老护理", "eldercare-nursing-industry", {"residents", "care-beds", "care-plans", "care-service-records"}),
    ("社会服务", "social-work-service-industry", {"service-beneficiaries", "social-cases", "social-activities", "social-assessments"}),
]


@pytest.mark.parametrize("industry, mod_id, expected_modules", PROFILES)
def test_health_education_profile_contract(industry, mod_id, expected_modules):
    assert industry_mod_id_for(industry) == mod_id
    assert canonical_mod_id_for_industry(industry) == mod_id
    assert resolve_industry_or_mod_id(mod_id) == (industry, mod_id)
    assert mod_id in open_industry_seed_mod_ids()
    assert industry_seed_mod_ids_for(industry) == [mod_id]
    path = mod_source_dir(mod_id, repo_root=ROOT)
    assert path is not None
    meta = parse_manifest(str(path))
    assert meta is not None and meta.id == mod_id
    assert meta.industry["id"] == industry
    assert validate_dependencies(meta, [ERP])
    assert not validate_dependencies(meta, [])
    assert meta.backend_entry == "blueprints"
    assert [item["path"] for item in meta.frontend_menu] == [f"/mod/{mod_id}/workspace"]
    assert (path / "backend/blueprints.py").is_file() and (path / "frontend/routes.js").is_file()
    schemas = meta.industry["subsystems"]
    assert set(schemas) == expected_modules
    assert not ({"customers", "products", "orders"} & set(schemas))
    for schema in schemas.values():
        assert schema["visible"] is False
        assert schema["implementation_status"] == "not_implemented"
        assert schema["business_contract"]
        fields = schema["fields"]
        assert len(fields) == len({field["key"] for field in fields})
        assert sum(field.get("required", False) for field in fields) >= 2
    baseline = load_industry_baseline_document()
    assert baseline["industry_packages"][industry]["initialization_profile"] is True
    assert baseline["industries"][industry]["host_mod_ids"] == [ERP]
    assert not baseline["industries"][industry].get("capability_mod_ids")
    catalog = build_onboarding_industry_catalog()
    assert len(set(catalog["company_industry_ids"])) == 63
    row = next(item for item in catalog["open_packages"] if item["industry_id"] == industry)
    assert row["mod_id"] == mod_id and row["selectable"] is True
    preset = json.loads((ROOT / "config/industry_presets.json").read_text(encoding="utf-8"))
    assert industry in preset["preset_ids"]
    assert preset["presets"][industry]["name"] == row["name"]
