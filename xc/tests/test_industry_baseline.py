from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.mod_sdk.industry_baseline import (
    build_industry_baseline_plan,
    build_onboarding_industry_catalog,
)


def test_industry_baseline_attendance_plan():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=["xcagi-planner-bridge"],
    )
    assert data["industry_id"] == "考勤"
    assert data["industry_package"]["product_name"] == "通用考勤模块"
    assert data["industry_package"]["mod_id"] == "attendance-industry"
    assert "customer_brand" not in (data.get("industry_package") or {})
    assert "xcagi-planner-bridge" in data["required_mod_ids"]
    assert "attendance-industry" in data["industry_mod_ids"]
    assert "xcagi-planner-bridge" not in data["missing_required_mod_ids"]
    assert "xcagi-erp-domain-bridge" in data["missing_required_mod_ids"]
    assert data["baseline_ready"] is False
    assert data["host_baseline_ready"] is False
    assert data["account_custom_ready"] is True
    assert data["industry_mod_ready"] is False
    pkg_group = next(g for g in data["groups"] if g["id"] == "industry_package")
    assert pkg_group["title"] == "行业包"
    assert pkg_group["items"][0]["label"] == "通用考勤模块"
    assert pkg_group["items"][0]["show_mod_id"] is False
    assert not any(g["id"] == "account_custom" for g in data["groups"])


def test_industry_baseline_attendance_legacy_entitlement_is_canonical_only():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=[
            "xcagi-planner-bridge",
            "xcagi-neuro-bus-bridge",
            "xcagi-erp-domain-bridge",
            "xcagi-planner-excel-tools",
        ],
        entitled_mod_ids={"taiyangniao-pro"},
    )
    assert data["account_custom_mod_ids"] == []
    assert data["missing_account_custom_mod_ids"] == []
    assert not any(g["id"] == "account_custom" for g in data["groups"])
    assert data["account_custom_ready"] is True


def test_industry_baseline_attendance_custom_installed():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=[
            "xcagi-planner-bridge",
            "xcagi-neuro-bus-bridge",
            "xcagi-erp-domain-bridge",
            "xcagi-planner-excel-tools",
            "xcagi-core-workflow-employees",
            "xcagi-office-employee-pack-bridge",
            "wechat-contacts-ai-employee",
            "taiyangniao-pro",
        ],
        entitled_mod_ids={"taiyangniao-pro"},
    )
    assert data["account_custom_ready"] is True
    assert data["missing_account_custom_mod_ids"] == []
    assert data["baseline_ready"] is True
    assert data["full_stack_ready"] is True


def test_industry_baseline_coating_with_entitled_custom():
    data = build_industry_baseline_plan(
        "涂料",
        installed_mod_ids=[
            "xcagi-planner-bridge",
            "xcagi-neuro-bus-bridge",
            "xcagi-erp-domain-bridge",
            "xcagi-planner-excel-tools",
            "xcagi-approval-bridge",
            "xcagi-customer-service-bridge",
        ],
        entitled_mod_ids={"sz-qsm-pro"},
    )
    custom_group = next(g for g in data["groups"] if g["id"] == "account_custom")
    custom_mod_ids = {it["mod_id"] for it in custom_group["items"]}
    assert "sz-qsm-pro" in custom_mod_ids
    assert "xcagi-core-workflow-employees" in custom_mod_ids
    assert data["account_custom_ready"] is False
    assert data["baseline_ready"] is False
    assert "sz-qsm-pro" in data["missing_account_custom_mod_ids"]


def test_onboarding_industry_catalog_neutral_names():
    cat = build_onboarding_industry_catalog()
    assert "涂料" in cat["open_industry_ids"]
    names = {p["industry_id"]: p["product_name"] for p in cat["open_packages"]}
    assert names["涂料"] == "涂料行业包"
    assert "太阳鸟" not in str(cat)
    assert "奇士美" not in str(cat)
    paint = next(p for p in cat["open_packages"] if p["industry_id"] == "涂料")
    assert paint["name"] == "涂料与新材料"
    assert "批次" in paint["scenario"]
    assert paint["selectable"] is True
    all_names = {
        p["industry_id"]: p["product_name"]
        for p in [*cat["open_packages"], *cat["preview_packages"]]
    }
    assert "考勤" not in all_names
    assert all_names["饰品包装"] == "饰品包装行业包"
    # Company identity and package delivery are separate contracts.
    general = next(p for p in cat["open_packages"] if p["industry_id"] == "通用")
    assert general["selectable"] is True
    assert general["name"] == "综合型企业"
    assert "管理端" not in all_names
    assert cat["preview_packages"] == []


def test_industry_baseline_generic_minimal():
    core = ["xcagi-planner-bridge", "xcagi-neuro-bus-bridge"]
    data = build_industry_baseline_plan("通用", installed_mod_ids=core)
    assert data["baseline_ready"] is False
    assert data["missing_required_mod_ids"] == ["xcagi-erp-domain-bridge"]
    data = build_industry_baseline_plan(
        "通用", installed_mod_ids=[*core, "xcagi-erp-domain-bridge"]
    )
    assert data["baseline_ready"] is True
    assert data["industry_mod_ids"] == ["xcagi-planner-bridge"]
    assert data["missing_initialization_profile_mod_ids"] == []


@pytest.mark.parametrize(
    "industry,profile",
    [
        ("通用", None),
        ("饰品包装", "accessories-packaging-industry"),
        ("涂料", "coating-industry"),
        ("批发", "wholesale-distribution-industry"),
        ("电商", "ecommerce-retail-industry"),
        ("餐饮", "restaurant-dining-industry"),
        ("酒店", "hotel-accommodation-industry"),
        ("旅游文体", "tourism-sports-venue-industry"),
        ("生活服务", "resident-repair-industry"),
        ("美容健康", "beauty-wellness-industry"),
        ("家政", "housekeeping-community-industry"),
        ("物流", "logistics-transport-industry"),
        ("连锁零售", "chain-retail-industry"),
        ("进出口", "import-export-industry"),
        ("供应链贸易", "supply-chain-trade-industry"),
        ("汽车流通", "automotive-sales-service-industry"),
        ("农产品流通", "agricultural-products-distribution-industry"),
        ("仓储配送", "warehousing-distribution-industry"),
        ("农业", "agriculture-planting-industry"),
        ("林牧渔业", "forestry-livestock-fisheries-industry"),
        ("能源电力", "energy-power-industry"),
        ("环保水务", "environment-water-industry"),
        ("采矿资源", "mining-resources-industry"),
        ("自定义行业", None),
    ],
)
def test_fresh_workspace_default_erp_and_only_neutral_profile(industry, profile):
    core = ["xcagi-planner-bridge", "xcagi-neuro-bus-bridge"]
    erp = "xcagi-erp-domain-bridge"
    data = build_industry_baseline_plan(
        industry, installed_mod_ids=core, entitled_mod_ids=set()
    )
    assert data["missing_required_mod_ids"] == [erp]
    assert data["missing_initialization_profile_mod_ids"] == ([profile] if profile else [])
    installed = [*core, erp, *([profile] if profile else [])]
    data = build_industry_baseline_plan(
        industry, installed_mod_ids=installed, entitled_mod_ids=set()
    )
    assert data["baseline_ready"]
    assert not data["missing_initialization_profile_mod_ids"]
    if industry == "饰品包装":
        assert "attendance-industry" in data["missing_optional_mod_ids"]
        assert "attendance-industry" not in data["missing_required_mod_ids"]


def test_industry_baseline_industry_package_installed():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=["attendance-industry"],
    )
    pkg = next(g for g in data["groups"] if g["id"] == "industry_package")
    assert "考勤" in pkg["hint"] or "排班" in pkg["hint"]
    assert data["custom_mod_ids"] == ["attendance-industry"]
    assert data["industry_mod_ready"] is True


def test_industry_baseline_canonical_industry_does_not_grant_account_custom():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=["attendance-industry"],
        entitled_mod_ids={"attendance-industry"},
    )

    assert data["account_custom_mod_ids"] == []
    assert all(g["id"] != "account_custom" for g in data["groups"])


def test_industry_baseline_legacy_sunbird_entitlement_does_not_restore_retired_mod():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=["attendance-industry"],
        entitled_mod_ids={"taiyangniao-pro"},
    )

    assert data["account_custom_mod_ids"] == []
    assert not any(g["id"] == "account_custom" for g in data["groups"])


@pytest.mark.parametrize("employee_tools_installed", [False, True])
@pytest.mark.parametrize("private_runtime_installed", [False, True])
def test_sunbird_packaging_industry_requires_separate_custom_runtime(
    employee_tools_installed, private_runtime_installed
):
    employee_tools = [
        "xcagi-core-workflow-employees",
        "xcagi-office-employee-pack-bridge",
    ]
    data = build_industry_baseline_plan(
        "饰品包装",
        installed_mod_ids=[
            "xcagi-planner-bridge",
            "xcagi-neuro-bus-bridge",
            "xcagi-erp-domain-bridge",
            "xcagi-planner-excel-tools",
            "xcagi-approval-bridge",
            "accessories-packaging-industry",
            "attendance-industry",
        ]
        + (employee_tools if employee_tools_installed else [])
        + (["sunbird-attendance-custom"] if private_runtime_installed else []),
        entitled_mod_ids={"taiyangniao-pro"},
        account_username="SUNBIRD",
    )

    assert data["industry_id"] == "饰品包装"
    assert data["industry_package"] == {
        "mod_id": "accessories-packaging-industry",
        "product_name": "饰品包装行业包",
    }
    assert data["industry_package_mod_ids"] == ["accessories-packaging-industry"]
    assert data["capability_mod_ids"] == ["attendance-industry"]
    module_group = next(g for g in data["groups"] if g["id"] == "business_modules")
    assert module_group["items"][0]["label"] == "通用考勤模块"
    # Public attendance and the retired package's alias cannot stand in for the
    # independently installed private conversion package. Keep the entitlement ID.
    custom_group = next(g for g in data["groups"] if g["id"] == "account_custom")
    conversion = next(it for it in custom_group["items"] if it["mod_id"] == "taiyangniao-pro")
    assert conversion["installed"] is private_runtime_installed
    assert conversion["runtime_mod_id"] == "sunbird-attendance-custom"
    assert data["account_custom_mod_ids"] == ["taiyangniao-pro", *employee_tools]
    assert data["missing_account_custom_mod_ids"] == (
        ([] if private_runtime_installed else ["taiyangniao-pro"])
        + ([] if employee_tools_installed else employee_tools)
    )
    assert data["account_delivery_seed_packages"][0]["mod_id"] == "sunbird-attendance-custom"
    assert data["full_stack_ready"] is (employee_tools_installed and private_runtime_installed)


@pytest.mark.parametrize("entitled", [set(), {"attendance-industry"}, {"sz-qsm-pro"}])
def test_public_attendance_or_other_customer_entitlement_does_not_grant_sunbird(entitled):
    data = build_industry_baseline_plan(
        "饰品包装",
        installed_mod_ids=["attendance-industry", "sunbird-attendance-custom"],
        entitled_mod_ids=entitled,
        account_username="SUNBIRD",
    )
    assert data["capability_mod_ids"] == ["attendance-industry"]
    assert data["account_custom_mod_ids"] == []
    assert not any(group["id"] == "account_custom" for group in data["groups"])
    assert data["account_delivery_seed_packages"] == []


def test_onboarding_catalog_open_industries_stay_selectable_unrelated_entitlement():
    # 新契约:开放引导行业(随产品分发的中性行业包)不再被"已购客户 Mod 权益"裁剪,
    # 即使账号只持有无关的客户 Mod,涂料等开放行业仍须保持可选。
    from app.mod_sdk.industry_baseline import (
        build_onboarding_industry_catalog,
        filter_onboarding_catalog_for_entitlements,
    )

    cat = build_onboarding_industry_catalog()
    filtered = filter_onboarding_catalog_for_entitlements(cat, {"taiyangniao-pro"})
    assert set(filtered["open_industry_ids"]) == set(cat["open_industry_ids"])
    assert "涂料" in filtered["open_industry_ids"]
    assert "考勤" not in filtered["open_industry_ids"]
    assert all(p["selectable"] for p in filtered["open_packages"])


def test_onboarding_catalog_open_industries_stay_selectable_empty_entitlement():
    # 新注册企业账号空权益时,开放引导行业一律可选(这是手机端选不到注册行业的根因修复)。
    from app.mod_sdk.industry_baseline import (
        build_onboarding_industry_catalog,
        filter_onboarding_catalog_for_entitlements,
    )

    cat = build_onboarding_industry_catalog()
    filtered = filter_onboarding_catalog_for_entitlements(cat, set())
    assert set(filtered["open_industry_ids"]) == set(cat["open_industry_ids"])
    assert all(p["selectable"] for p in filtered["open_packages"])


def test_onboarding_catalog_both_entitled():
    from app.mod_sdk.industry_baseline import (
        build_onboarding_industry_catalog,
        filter_onboarding_catalog_for_entitlements,
    )

    cat = build_onboarding_industry_catalog()
    filtered = filter_onboarding_catalog_for_entitlements(
        cat, {"taiyangniao-pro", "sz-qsm-pro", "attendance-industry"}
    )
    assert "涂料" in filtered["open_industry_ids"]
    assert "考勤" not in filtered["open_industry_ids"]


@pytest.mark.asyncio
async def test_onboarding_catalog_request_uses_authorization_session(monkeypatch):
    import app.enterprise.mod_entitlements as entitlements
    import app.infrastructure.auth.dependencies as auth_deps
    import app.mod_sdk.industry_baseline as industry_baseline

    called = {"sync": False}

    async def fake_sync(_request):
        called["sync"] = True

    monkeypatch.setattr(auth_deps, "resolve_session_user", lambda _request: None)
    monkeypatch.setattr(entitlements, "enterprise_mod_filter_active", lambda: True)
    monkeypatch.setattr(entitlements, "sync_entitlements_from_request", fake_sync)
    monkeypatch.setattr(entitlements, "is_admin_account_session", lambda: False)
    monkeypatch.setattr(
        entitlements,
        "get_cached_entitled_client_mod_ids",
        lambda: {"taiyangniao-pro"},
    )
    monkeypatch.setattr(
        industry_baseline,
        "build_onboarding_industry_catalog",
        lambda: {
            "open_industry_ids": ["涂料", "考勤"],
            "open_packages": [
                {"industry_id": "涂料", "mod_id": "coating-industry"},
                {"industry_id": "考勤", "mod_id": "attendance-industry"},
            ],
            "preview_packages": [],
        },
    )

    request = SimpleNamespace(headers={"Authorization": "Bearer sid-1"}, cookies={})
    catalog = await industry_baseline.build_onboarding_industry_catalog_for_request(request)

    assert called["sync"] is True
    assert catalog["enterprise_filter_applied"] is True
    # 考勤是系统 Mod，旧目录不得将它恢复为新的行业选项。
    assert catalog["open_industry_ids"] == ["涂料"]


@pytest.mark.asyncio
async def test_industry_baseline_request_uses_authorization_session(monkeypatch):
    import app.enterprise.mod_entitlements as entitlements
    import app.mod_sdk.industry_baseline as industry_baseline

    called = {"sync": False, "kwargs": None}

    async def fake_sync(_request):
        called["sync"] = True

    def fake_plan(_industry_id, **kwargs):
        called["kwargs"] = kwargs
        return {"industry_id": "考勤"}

    monkeypatch.setattr(entitlements, "enterprise_mod_filter_active", lambda: True)
    monkeypatch.setattr(entitlements, "sync_entitlements_from_request", fake_sync)
    monkeypatch.setattr(entitlements, "is_admin_account_session", lambda: False)
    monkeypatch.setattr(
        entitlements,
        "get_cached_entitled_client_mod_ids",
        lambda: {"taiyangniao-pro"},
    )
    monkeypatch.setattr(industry_baseline, "build_industry_baseline_plan", fake_plan)

    request = SimpleNamespace(headers={"Authorization": "Bearer sid-1"}, cookies={})
    result = await industry_baseline.build_industry_baseline_plan_for_request(request, "考勤")

    assert result == {"industry_id": "考勤"}
    assert called["sync"] is True
    assert called["kwargs"]["entitled_mod_ids"] == {"taiyangniao-pro"}


def test_industry_baseline_unknown_falls_back_to_generic():
    data = build_industry_baseline_plan("不存在的行业", installed_mod_ids=[])
    assert data["industry_id"] == "不存在的行业"
    assert "xcagi-planner-bridge" in data["missing_required_mod_ids"]


def test_account_custom_skip_gate_for_admin():
    data = build_industry_baseline_plan(
        "考勤",
        installed_mod_ids=["xcagi-planner-bridge"],
        entitled_mod_ids={"taiyangniao-pro"},
        skip_account_custom_gate=True,
    )
    assert data["account_custom_ready"] is True
    assert data["missing_account_custom_mod_ids"] == []


def test_attendance_is_not_a_new_industry_identity():
    from types import SimpleNamespace

    from app.mod_sdk.industry_baseline import is_new_industry_choice_allowed

    current = SimpleNamespace(industry_id="电商")
    legacy = SimpleNamespace(industry_id="考勤")
    assert not is_new_industry_choice_allowed("考勤", current)
    assert not is_new_industry_choice_allowed("attendance-industry", current)
    assert is_new_industry_choice_allowed("考勤", legacy)
    assert is_new_industry_choice_allowed("制造业", current)


def test_pms_is_optional_system_not_an_industry_or_seed():
    from app.mod_sdk.industry_baseline import (
        is_new_industry_choice_allowed,
        load_industry_baseline_document,
    )
    from app.mod_sdk.industry_seed import open_industry_seed_mod_ids, resolve_industry_or_mod_id

    mod_id = "xcagi-pms"
    baseline = load_industry_baseline_document()
    assert mod_id in baseline["system_mod_ids"]
    assert mod_id not in baseline["bundled_system_seed_ids"]
    assert not is_new_industry_choice_allowed(mod_id, None)
    assert not is_new_industry_choice_allowed(mod_id, SimpleNamespace(industry_id="电商"))
    assert not is_new_industry_choice_allowed(mod_id, SimpleNamespace(industry_id=mod_id))
    assert mod_id not in open_industry_seed_mod_ids()
    assert resolve_industry_or_mod_id(mod_id) == (None, None)
    for industry in baseline["onboarding_open_industry_ids"]:
        assert mod_id not in build_industry_baseline_plan(industry)["required_mod_ids"]


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "{",
        "[]",
        '{"industries": {}}',
        '{"industries": {}, "system_mod_ids": []}',
        '{"industries": {}, "system_mod_ids": "xcagi-pms"}',
        '{"industries": {}, "system_mod_ids": ["xcagi-pms", 123]}',
        '{"industries": {}, "system_mod_ids": ["xcagi-pms"], "legacy_only_industry_ids": 123}',
        '{"industries": {"通用": {}}, "system_mod_ids": ["xcagi-pms"], "legacy_only_industry_ids": []}',
    ],
)
def test_industry_write_classification_fails_closed_and_recovers(tmp_path, monkeypatch, invalid):
    from app.mod_sdk import industry_baseline as baseline

    valid = baseline.load_industry_baseline_document()
    path = tmp_path / "industry_baseline.json"
    monkeypatch.setattr(baseline, "resolve_fhd_config_dir", lambda: tmp_path)
    path.write_text(json.dumps(valid), encoding="utf-8")
    assert baseline.load_industry_baseline_document() == valid
    assert baseline.is_new_industry_choice_allowed("电商", None)
    if invalid is None:
        path.unlink()
    else:
        path.write_text(invalid, encoding="utf-8")
    for user in (None, {"industry_id": "电商"}, SimpleNamespace(industry_id="考勤")):
        for iid in [*valid["system_mod_ids"], "电商", "考勤"]:
            assert not baseline.is_new_industry_choice_allowed(iid, user)
    baseline.load_industry_baseline_document()
    path.write_text(json.dumps(valid), encoding="utf-8")
    assert baseline.load_industry_baseline_document() == valid
    assert baseline.is_new_industry_choice_allowed("电商", None)
    assert not baseline.is_new_industry_choice_allowed("xcagi-pms", None)
    assert baseline.is_new_industry_choice_allowed("考勤", SimpleNamespace(industry_id="考勤"))
