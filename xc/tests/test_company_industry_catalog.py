"""Company identity parity and separation from installed industry packages."""
from app.mod_sdk.host_profile import load_industry_presets_document
from app.mod_sdk.industry_baseline import (
    build_onboarding_industry_catalog,
    filter_onboarding_catalog_for_entitlements,
)


def test_company_catalog_all_choices_match_shared_document():
    document = load_industry_presets_document()["company_industry_catalog"]
    expected = document["options"]
    catalog = build_onboarding_industry_catalog()
    ids = [item["id"] for item in expected]
    assert len(ids) == len(set(ids)) == 63
    assert len(document["categories"]) == 9
    assert catalog["open_industry_ids"] == ids
    assert catalog["company_industry_ids"] == ids
    assert catalog["company_industry_categories"] == document["categories"]
    assert catalog["preview_packages"] == []
    assert {"管理端", "考勤", "attendance-industry"}.isdisjoint(ids)
    for option, row in zip(expected, catalog["open_packages"], strict=True):
        assert row["industry_id"] == option["id"]
        assert row["name"] == option["name"]
        assert row["scenario"] == option["scenario"]
        assert row["category_id"] == option["categoryId"]
        assert row["selectable"] is True


def test_company_identity_does_not_require_or_grant_industry_mod():
    catalog = build_onboarding_industry_catalog()
    for entitled in (set(), {"unrelated-mod"}, {"attendance-industry"}):
        filtered = filter_onboarding_catalog_for_entitlements(catalog, entitled)
        assert filtered["open_industry_ids"] == catalog["open_industry_ids"]
        assert filtered["open_packages"] == catalog["open_packages"]
    rows = {row["industry_id"]: row for row in catalog["open_packages"]}
    for iid in ("软件信息", "酒店"):
        assert rows[iid]["mod_id"] == ""
        assert rows[iid]["product_name"] == ""
    assert rows["涂料"]["mod_id"] == "coating-industry"
    for iid, mod_id in (
        ("医疗健康", "healthcare-service-industry"),
        ("教育", "education-training-industry"),
        ("养老护理", "eldercare-nursing-industry"),
        ("社会服务", "social-work-service-industry"),
    ):
        assert rows[iid]["mod_id"] == mod_id
