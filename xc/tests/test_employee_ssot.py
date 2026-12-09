"""员工 & 部门 SSOT 派生 + 自动派生守卫（合并后：唯一生成器 = sync_duty_roster.py）。

源：config/duty_roster.json（departments/areas 六线 + enterprise_layers/enterprise_employees 企业端）。
派生：app/mod_sdk/employee_ssot.py（运行时）+ scripts/dev/sync_duty_roster.py（产品投影 CI 生成，--check 守卫）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

FHD = Path(__file__).resolve().parents[1]
REPO = FHD.parent
SSOT_JSON = FHD / "config" / "duty_roster.json"
ENTERPRISE_LAYER_IDS = {"tools", "execution", "service", "management"}


def _doc() -> dict:
    return json.loads(SSOT_JSON.read_text(encoding="utf-8"))


# ── 结构 ──────────────────────────────────────────────────────────────────
def test_admin_six_departments():
    assert len(_doc()["departments"]) == 6


def test_enterprise_four_layers():
    assert {l["id"] for l in _doc()["enterprise_layers"]} == ENTERPRISE_LAYER_IDS


def test_enterprise_employees_valid():
    for eid, m in _doc()["enterprise_employees"].items():
        assert m["enterprise_layer"] in ENTERPRISE_LAYER_IDS, eid
        assert m["listing"] in {"listed", "unlisted"}, eid


# ── 派生 ──────────────────────────────────────────────────────────────────
def test_enterprise_org_partitions_listed_unlisted():
    from app.mod_sdk.employee_ssot import (
        derive_enterprise_org,
        listed_employee_ids,
        load_enterprise_employees,
        unlisted_employee_ids,
    )

    org = derive_enterprise_org()
    assert [l["id"] for l in org["layers"]] == ["tools", "execution", "service", "management"]
    listed, unlisted = listed_employee_ids(), unlisted_employee_ids()
    assert listed.isdisjoint(unlisted)
    assert listed | unlisted == set(load_enterprise_employees())
    assert {"lan_gate"} <= listed
    assert "wechat_contacts" not in listed  # wechat 已迁移至客来来，不再属于本仓企业组织


def test_enterprise_layer_for_ssot_then_keyword():
    from app.mod_sdk.employee_ssot import enterprise_layer_for

    assert enterprise_layer_for("label_print") == "execution"  # SSOT 命中
    assert enterprise_layer_for("whatever", manifest_layer="工具层") == "tools"  # manifest 优先
    assert enterprise_layer_for("some-shipment-label-printer") == "execution"  # 关键词推断
    assert enterprise_layer_for("totally-unknown-xyz") == "management"


def test_admin_on_duty_is_planned_intersect_installed():
    from app.mod_sdk.duty_roster import all_planned_duty_employee_ids
    from app.mod_sdk.employee_ssot import derive_admin_duty_roster

    planned = all_planned_duty_employee_ids()
    sample = set(list(planned)[:3]) | {"not-a-planned-employee"}
    admin = derive_admin_duty_roster(installed_ids=sample)
    assert len(admin["departments"]) == 6
    assert set(admin["on_duty_employee_ids"]) == planned & sample


# ── 单一生成器守卫：sync_duty_roster.py 产品投影无漂移 ──────────────────────
def test_sync_duty_roster_targets_in_sync():
    """通过产品生成器核对桌面端、目录、企业端、移动端及统一仓商店投影。"""
    result = subprocess.run(
        [sys.executable, str(FHD / "scripts" / "dev" / "sync_duty_roster.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        "sync_duty_roster 派生漂移，请运行 python scripts/dev/sync_duty_roster.py --generate\n"
        + result.stdout
        + result.stderr
    )


def test_retiring_employee_updates_store_projections(tmp_path, monkeypatch):
    """Synthetic retirement must invalidate stale store projections without deleting a real role."""
    import ast
    import runpy

    generator = runpy.run_path(str(FHD / "scripts" / "dev" / "sync_duty_roster.py"))
    doc = _doc()
    retired = "security-secrets-guard"
    for block in doc["areas"].values():
        block["ids"] = [eid for eid in block["ids"] if eid != retired]
    for department in doc["departments"].values():
        for block in department["subzones"].values():
            block["ids"] = [eid for eid in block["ids"] if eid != retired]
    for name, ids in doc["management_professions"].items():
        doc["management_professions"][name] = [eid for eid in ids if eid != retired]

    targets = generator["TARGETS"]
    for target in ("market", "modstore"):
        original = targets[target].read_text(encoding="utf-8")
        assert retired in original
        path = tmp_path / targets[target].name
        path.write_text(original, encoding="utf-8")
        monkeypatch.setitem(targets, target, path)
        manifests = generator["scan_employee_manifests"]()
        assert not generator["check_target"](target, doc, manifests)
        updated = generator["generate_target"](target, doc, manifests)
        assert retired not in updated
        path.write_text(updated, encoding="utf-8")
        assert generator["check_target"](target, doc, manifests)
        if target == "modstore":
            tree = ast.parse(updated)
            values = {
                node.target.id: ast.literal_eval(node.value)
                for node in tree.body
                if isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id in {"YUANGON_AREAS", "SIX_LINE_DEPARTMENTS"}
            }
            assert values == {
                "YUANGON_AREAS": doc["areas"],
                "SIX_LINE_DEPARTMENTS": doc["departments"],
            }


# ── 守卫：前端 EMP_ID_LAYER 不得与 SSOT enterprise_employees 重叠 ──────────
def test_frontend_emp_id_layer_no_overlap_with_ssot():
    import re

    ts = (FHD / "frontend" / "src" / "constants" / "enterpriseWorkflowEstablishment.ts").read_text(
        encoding="utf-8"
    )
    block = ts[ts.index("EMP_ID_LAYER") :]
    block = block[: block.index("}")]
    emp_layer_ids = set(re.findall(r"(\w+):\s*'\w+'", block))
    overlap = emp_layer_ids & set(_doc()["enterprise_employees"])
    assert not overlap, f"EMP_ID_LAYER 与 SSOT 重叠（应只留 SSOT 外条目）: {sorted(overlap)}"


# ── 消费层：API 端点派生自同一 SSOT ──────────────────────────────────────
def test_platform_shell_employee_ssot_endpoint(monkeypatch):
    """GET /api/platform-shell/employee-ssot（桌面/网页）派生自 SSOT。"""
    import asyncio
    from types import SimpleNamespace

    from fastapi import Request, Response

    from app.fastapi_routes.platform_shell_routes import platform_shell_employee_ssot

    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda request: SimpleNamespace(id=1, tier="admin", role="admin", tenant_id=None),
    )
    resp = asyncio.run(
        platform_shell_employee_ssot(Request({"type": "http", "headers": []}), Response())
    )
    assert resp["success"] is True
    assert len(resp["data"]["admin"]["departments"]) == 6
    assert len(resp["data"]["enterprise"]["layers"]) == 4
    assert isinstance(resp["data"].get("contacts"), list)
    assert resp["data"]["contacts"]


def test_mobile_employee_ssot_payload_matches_kotlin_dto():
    """手机端 employee-ssot 派生自同一 SSOT；JSON 键须与 Android Kotlin DTO 对齐。"""
    from types import SimpleNamespace

    from fastapi import Request

    import app.fastapi_routes.mobile_api
    from app.fastapi_routes.mobile_api_extensions import _employee_ssot_payload

    principal = SimpleNamespace(id=1, tier="admin", role="admin", tenant_id=None)
    payload = _employee_ssot_payload(Request({"type": "http", "headers": []}), principal)
    assert {"schema_version", "admin", "enterprise", "contacts"} <= set(payload)
    assert len(payload["admin"]["departments"]) == 6
    assert len(payload["enterprise"]["layers"]) == 4
    dept0 = payload["admin"]["departments"][0]
    assert {"id", "label", "employees", "planned_count", "on_duty_count"} <= set(dept0)
    assert isinstance(payload["contacts"], list)
    assert payload["contacts"], "contacts 不能为空"
    sample = payload["contacts"][0]
    assert {
        "employee_id",
        "display_name",
        "source",
        "installed",
        "runnable",
        "contact_route",
        "mobile_contact_route",
    } <= set(sample)


def test_employee_contacts_installed_planned_and_super():
    from app.mod_sdk.duty_roster import all_planned_duty_employee_ids
    from app.mod_sdk.employee_ssot import derive_employee_contacts

    planned = all_planned_duty_employee_ids()
    sample_installed = set(list(planned)[:2])
    contacts = derive_employee_contacts(installed_ids=sample_installed)
    by_id = {row["employee_id"]: row for row in contacts}

    assert by_id["codex-super-employee"]["pinned"] is True
    assert by_id["codex-super-employee"]["source"] == "codex"
    assert by_id["codex-super-employee"]["runnable"] is True

    installed_row = next(row for row in contacts if row["employee_id"] in sample_installed)
    assert installed_row["source"] == "installed"
    assert installed_row["installed"] is True
    assert installed_row["runnable"] is True

    planned_only = next(row for row in contacts if row["employee_id"] in planned - sample_installed)
    assert planned_only["source"] == "planned"
    assert planned_only["installed"] is False
    assert planned_only["runnable"] is False
    assert (
        planned_only["display_name"] != planned_only["employee_id"] or planned_only["employee_id"]
    )


def test_digest_dispatch_derives_from_roster_ssot(monkeypatch):
    """MODstore digest 产线路由派生自 roster SSOT（生成的 duty_roster），覆盖全编制。"""
    modstore_dir = REPO / "成都修茈科技有限公司" / "MODstore_deploy"
    monkeypatch.syspath_prepend(str(modstore_dir))
    from modstore_server.digest_vibe_line_dispatch import build_employee_dispatch_map

    from app.mod_sdk.duty_roster import all_planned_duty_employee_ids

    dispatch = build_employee_dispatch_map()  # 不传参 → SSOT 派生
    planned = set(all_planned_duty_employee_ids())
    assert not (planned - set(dispatch)), "编制员工未被产线派生覆盖"
    assert "P-App" in dispatch["deploy-release-officer"]
    assert set(dispatch) == planned


def test_retired_roster_requires_removal_from_active_sources_and_projects_history():
    import ast
    import runpy

    import pytest

    gen = runpy.run_path(str(FHD / "scripts/dev/sync_duty_roster.py"))
    pid = "former-internal-role"
    doc = {"retired_employee_ids": [pid], "areas": {}, "departments": {}}
    validate = gen["validate_retired_employees"]
    for extra, manifests in (
        ({}, {pid: {}}),
        ({"areas": {"ops": {"ids": [pid]}}}, {}),
        ({"departments": {"ops": {"subzones": {"group": {"ids": [pid]}}}}}, {}),
        ({"management_professions": {"audit": [pid]}}, {}),
        ({"enterprise_employees": {"customer": {"mod_id": pid}}}, {}),
        ({"enterprise_employees": {pid: {"mod_id": "other"}}}, {}),
        ({"retired_employee_ids": [pid, pid]}, {}),
        ({"retired_employee_ids": [" Noncanonical "]}, {}),
    ):
        with pytest.raises(ValueError):
            validate({**doc, **extra}, manifests)
    validate(doc, {})
    source = gen["TARGETS"]["modstore"].read_text(encoding="utf-8")
    projected = gen["generate_modstore_duty_roster_py"](source, doc)
    blocks = {
        node.target.id: ast.literal_eval(node.value)
        for node in ast.parse(projected).body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id in {"RETIRED_DUTY_EMPLOYEE_IDS", "YUANGON_AREAS", "SIX_LINE_DEPARTMENTS"}
    }
    assert blocks == {
        "RETIRED_DUTY_EMPLOYEE_IDS": [pid],
        "YUANGON_AREAS": {},
        "SIX_LINE_DEPARTMENTS": {},
    }


def test_modstore_roster_generation_preserves_literals_and_is_idempotent():
    import ast
    import runpy

    gen = runpy.run_path(str(FHD / "scripts/dev/sync_duty_roster.py"))
    source = gen["TARGETS"]["modstore"].read_text(encoding="utf-8")
    doc = {
        "areas": {
            "review": {
                "label": '核对 "交付"\\记录\n客户\'确认',
                "ids": ["first-officer", "second-officer"],
                "enabled": True,
                "optional": None,
            }
        },
        "departments": {},
        "retired_employee_ids": ["former-officer"],
        "management_skill_owners": {"former-officer": "first-officer"},
    }
    generate = gen["generate_modstore_duty_roster_py"]
    projected = generate(source, doc)
    values = {
        node.target.id: ast.literal_eval(node.value)
        for node in ast.parse(projected).body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }
    assert values["YUANGON_AREAS"] == doc["areas"]
    assert values["SIX_LINE_DEPARTMENTS"] == doc["departments"]
    assert values["RETIRED_DUTY_EMPLOYEE_IDS"] == doc["retired_employee_ids"]
    assert values["MANAGEMENT_SKILL_OWNERS"] == doc["management_skill_owners"]
    assert generate(projected, doc) == projected
    assert "def all_planned_employee_ids()" in projected
