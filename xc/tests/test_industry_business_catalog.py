"""Each public company choice resolves to an explicit enterprise business entry."""
import json
from pathlib import Path

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.mod_sdk.industry_baseline import build_onboarding_industry_catalog
from app.mod_sdk.industry_seed import industry_mod_id_for
from tests.fixtures.industry_entry import installed_entry
from app.mod_sdk.mod_source_paths import mod_source_dir

ROOT = Path(__file__).resolve().parents[1]


def test_all_company_choices_reach_their_business_package():
    document = json.loads((ROOT / "config/industry_presets.json").read_text(encoding="utf-8"))
    baseline = json.loads((ROOT / "config/industry_baseline.json").read_text(encoding="utf-8"))
    options = document["company_industry_catalog"]["options"]
    options_by_id = {row["id"]: row for row in options}
    assert len(options) == len(options_by_id) == 63
    assert set(options_by_id) == set(baseline["onboarding_open_industry_ids"])
    assert set(options_by_id) <= set(document["presets"])
    catalog = build_onboarding_industry_catalog()
    ids = set()
    for row in catalog["open_packages"]:
        iid = row["industry_id"]
        mid = industry_mod_id_for(iid)
        assert row["selectable"] and row["mod_id"] == mid and mid not in ids
        ids.add(mid)
        if iid == "通用":
            assert mid == "xcagi-planner-bridge"
            assert "xcagi-erp-domain-bridge" in baseline["industries"][iid]["host_mod_ids"]
            continue
        directory = mod_source_dir(mid, repo_root=ROOT)
        assert directory == ROOT / "mods" / "industry" / mid
        assert validate_industry_manifest(directory / "manifest.json") == []
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["industry"]["id"] == iid
        assert callable(installed_entry(directory, mid).register_fastapi_routes)
        assert (directory / (manifest["frontend"]["routes"] + ".js")).is_file()
        assert any(entry["path"].startswith(f"/mod/{mid}/") for entry in manifest["frontend"]["menu"])
    assert len(ids) == 63
