import json

from modstore_server import solution_capabilities as capabilities
from modstore_server.solution_advisor_catalog import build_solution_manifest
from scripts.package_advisor_source import package_advisor_source
from tests.fixtures.solution_catalog import catalogue as catalogue
from tests.test_catalog_auto_publish import signing_key as signing_key


def test_advisor_source_in_short_image_layout(monkeypatch, tmp_path):
    host = tmp_path / "configured"
    (host / "mods").mkdir(parents=True)
    monkeypatch.setattr(capabilities, "__file__", "/app/modstore_server/solution_capabilities.py")
    monkeypatch.setattr("modman.repo_config.resolved_xcagi", lambda _: host)
    assert capabilities._host_source_root() == host


def test_image_catalog_discovers_public_modules_without_host_checkout(tmp_path, monkeypatch):
    source = tmp_path / "build" / "xc"
    config = source / "config"
    config.mkdir(parents=True)
    (config / "industry_baseline.json").write_text(json.dumps({"system_mod_ids": ["xcagi-wms"]}))
    (config / "industry_presets.json").write_text("{}")
    for pid, public in (("xcagi-wms", True), ("customer-module", False)):
        path = source / "mods" / "system" / pid
        path.mkdir(parents=True)
        (path / "implementation.py").write_text("raise AssertionError")
        (path / "manifest.json").write_text(
            json.dumps(
                {
                    "id": pid,
                    "name": pid,
                    "public_listing": public,
                    "mod_category": "system",
                }
            )
        )
    employee = source / "mods" / "employees" / "warehouse-assistant"
    employee.mkdir(parents=True)
    (employee / "manifest.json").write_text(
        json.dumps(
            {
                "id": "warehouse-assistant",
                "artifact": "employee_pack",
                "public_listing": True,
            }
        )
    )
    runtime = tmp_path / "image" / "app"
    packaged = runtime / "advisor_source"
    package_advisor_source(source, packaged)
    monkeypatch.setattr(
        capabilities, "__file__", str(runtime / "modstore_server/solution_capabilities.py")
    )
    monkeypatch.setattr("modman.repo_config.resolved_xcagi", lambda _: None)
    assert capabilities._host_source_root() == packaged
    candidates = capabilities.public_configuration_candidates()
    assert candidates["xcagi-wms"]["type"] == "system"
    assert candidates["warehouse-assistant"]["type"] == "employee"
    assert capabilities.public_configuration_aliases()["库存盘点"] == "xcagi-wms"
    assert sorted(
        path.relative_to(packaged).as_posix() for path in packaged.rglob("*") if path.is_file()
    ) == [
        "config/industry_baseline.json",
        "config/industry_presets.json",
        "mods/warehouse-assistant/manifest.json",
        "mods/xcagi-wms/manifest.json",
    ]


def test_legacy_office_planning_reads_only_public_identity(tmp_path, monkeypatch):
    host = tmp_path / "xc"
    for pid, extra in (
        ("excel-full-read-employee", {}),
        ("pdf-generate-employee", {"public_listing": False}),
        ("ppt-generate-employee", {"scope": "account"}),
        ("unlisted-employee", {}),
    ):
        path = host / "mods" / "_employees" / pid
        path.mkdir(parents=True)
        (path / "manifest.json").write_text(
            json.dumps(
                {
                    "id": pid,
                    "name": "内部旧名称",
                    "artifact": "employee_pack",
                    **extra,
                }
            )
        )
    monkeypatch.setattr(capabilities, "_host_source_root", lambda: host)
    rows = capabilities.public_configuration_candidates()
    assert set(rows) == {"excel-full-read-employee"}
    assert rows["excel-full-read-employee"]["name"] == "Excel 读取员"
    assert rows["excel-full-read-employee"]["type"] == "employee"
    assert "内部旧名称" not in str(rows)


def test_hot_update_uses_published_snapshot_ahead_of_stale_release(tmp_path, monkeypatch):
    live = tmp_path / "release" / "site" / "MODstore_deploy"
    stale = tmp_path / "release" / "xc"
    snapshot = live / ".advisor-sources" / "revision"
    (stale / "mods").mkdir(parents=True)
    (snapshot / "mods").mkdir(parents=True)
    monkeypatch.setattr(
        capabilities, "__file__", str(live / "modstore_server/solution_capabilities.py")
    )
    monkeypatch.setattr("modman.repo_config.resolved_xcagi", lambda _: stale)
    assert capabilities._host_source_root() == stale
    (live / "advisor_source.current").symlink_to(snapshot)
    assert capabilities._host_source_root() == snapshot


def test_public_capability_projection_does_not_offer_private_or_source_only_install(
    catalogue, monkeypatch, tmp_path
):
    from modstore_server import solution_capabilities as caps
    from modstore_server.solution_manifest import semantic_requirements

    root = tmp_path / "xc"
    for mid, scope, public in (
        ("source-only", "global", True),
        ("account-secret", "account", True),
        ("unpublished-secret", "global", False),
    ):
        directory = root / "mods" / "system" / mid
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(
            json.dumps(
                {
                    "id": mid,
                    "artifact": "mod",
                    "name": mid,
                    "version": "1.0.0",
                    "scope": scope,
                    "public_listing": public,
                    "mod_category": "system",
                }
            ),
            encoding="utf-8",
        )
    monkeypatch.setattr(caps, "_host_source_root", lambda: root)
    question = "请设计库存采购财务方案"
    context = caps.public_capability_context(catalogue, [question])
    candidates = {item["id"]: item for item in context["candidates"]}
    assert {"xcagi-wms", "finance-test", "procurement-test", "source-only"} <= candidates.keys()
    assert not {"private-hide", "account-secret", "unpublished-secret"} & candidates.keys()
    assert "尚未核实可交付" in candidates["source-only"]["source"]
    plan = {
        "context_sources": [],
        "steps": [
            {
                "action": "同步订单与库存",
                "input": "订单",
                "output": "库存表",
                "acceptance": "记录一致",
                "search_terms": ["source-only"],
                "sources": [1],
                "requires": [],
            }
        ],
    }
    requirements = semantic_requirements([question], json.dumps(plan, ensure_ascii=False))
    items = build_solution_manifest(catalogue, requirements)["steps"][0]["items"]
    assert items == [{"kind": "custom", "status": "pending_custom", "name": "source-only"}]
