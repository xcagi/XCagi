import hashlib
import json
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.test_catalog_auto_publish import signing_key as signing_key

from modstore_server.agent_butler_api import ButlerMessageDTO, CorpChatDTO, butler_corp_chat
from modstore_server.models import CatalogItem, User
from modstore_server.solution_advisor_catalog import CatalogLookupUnavailable, build_solution_manifest
from modstore_server.solution_manifest import WorkflowTooLarge, requests_workflow, workflow_actions


@pytest.fixture
def catalogue(tmp_path, monkeypatch, signing_key):
    from app.infrastructure.mods.package_signing import sign_members

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    CatalogItem.__table__.create(engine)
    root = tmp_path / "files"
    root.mkdir()
    packages = []
    with Session(engine) as db:
        for mid, name, extra in (
            ("xcagi-wms", "WMS 仓储管理", {"scope": "global"}),
            ("parcel-industry", "快递配送行业包", {"industry": {"id": "快递配送"}}),
            ("table-summary", "表格汇总", {"mod_category": "foundation"}),
            ("reconcile-employee", "对账专员", {"artifact": "employee_pack"}),
            ("unclassified", "特殊整理", {}),
            ("private-hide", "甲公司归档", {"scope": "account"}),
            ("test-bundle", "旧组合", {"artifact": "bundle"}),
            ("broken-release", "损坏归档", {"mod_category": "foundation"}),
            ("unsigned-old", "未签名归档", {"mod_category": "foundation"}),
            ("unsafe-version", "失效版本", {"mod_category": "foundation", "version": "1/escape"}),
            ("changed-archive", "登记摘要失效", {"mod_category": "foundation"}),
            ("table-read-a", "读取表格 A", {"mod_category": "foundation", "tags": ["试验读取"]}),
            ("table-read-b", "读取表格 B", {"mod_category": "foundation", "tags": ["试验读取"]}),
        ):
            manifest = {"id": mid, "name": name, "version": "1.3.1", "artifact": "mod", "public_listing": True, **extra}
            archive = root / (mid + ".zip")
            with zipfile.ZipFile(archive, "w") as file:
                data = json.dumps(manifest).encode()
                members = [("manifest.json", data)]
                file.writestr("manifest.json", data)
                if mid != "unsigned-old":
                    file.writestr("META-INF/signature.json", sign_members(members, manifest, signing_key))
                if mid == "changed-archive":
                    file.writestr("unapproved.txt", "file added after signing")
            sha = hashlib.sha256(archive.read_bytes()).hexdigest()
            packages.append({**manifest, "stored_filename": archive.name, "sha256": sha})
            db.add(CatalogItem(pkg_id=mid, name=name, version=manifest["version"], artifact=manifest["artifact"],
                               description="支持试验读取" if "tags" in manifest else "",
                               is_public=True, compliance_status="approved", price=0,
                               stored_filename=archive.name, sha256=sha))
            if mid == "broken-release":
                archive.write_bytes(b"changed after listing")
        db.commit()
        (tmp_path / "packages.json").write_text(json.dumps({"packages": packages}))
        yield db
    engine.dispose()


def test_original_steps_exact_types_versions_and_gaps(catalogue):
    draft = build_solution_manifest(catalogue, "WMS 仓储管理 → 快递配送行业包 → 表格汇总 → 对账专员 → 参考客户专属阈值发货")
    steps = draft["steps"]
    items = [step["items"][0] for step in steps]
    assert [item["kind"] for item in items] == ["system", "industry", "foundation", "employee", "custom"]
    for row in items[:4]:
        source = catalogue.query(CatalogItem).filter_by(pkg_id=row["package_id"]).one()
        assert row["status"] == "ready" and row["sha256"] == source.sha256 and row["version"] == source.version
    assert steps[4] == {"action": "参考客户专属阈值发货", "items": [
        {"kind": "custom", "status": "pending_custom", "name": "参考客户专属阈值发货"}]}
    for step in build_solution_manifest(catalogue, "特殊整理 → 甲公司归档 → 旧组合 → 损坏归档 → 未签名归档 → 失效版本 → 登记摘要失效 → 试验读取")["steps"]:
        assert step["items"] == [{"kind": "custom", "status": "pending_custom", "name": step["action"]}]
    mixed = build_solution_manifest(catalogue, "WMS 仓储管理按客户专属阈值发货")
    assert [item["status"] for item in mixed["steps"][0]["items"]] == ["ready", "pending_custom"]


def test_owner_bound_custom_reused_only_for_exact_subject(catalogue, monkeypatch):
    import modstore_server.solution_manifest as planner
    released = {"id": "acme-month", "name": "甲公司月结", "version": "1.0.2",
                "sha256": "a" * 64, "owner_user_id": 7}
    owners = []

    def private(owner):
        owners.append(owner)
        return [released]
    monkeypatch.setattr(planner, "_private_releases", private)
    question = "甲公司月结"
    assert build_solution_manifest(catalogue, question)["steps"][0]["items"][0]["status"] == "pending_custom"
    assert owners == []
    assert build_solution_manifest(catalogue, question, owner_id=7)["steps"][0]["items"] == [
        {"kind": "custom", "status": "ready", "name": "甲公司月结", "package_id": "acme-month",
         "version": "1.0.2", "sha256": "a" * 64}]
    assert build_solution_manifest(catalogue, question, owner_id=8)["steps"][0]["items"][0]["status"] == "pending_custom"


@pytest.mark.asyncio
async def test_public_goal_and_followup_use_verified_planner_without_issuing_codes(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("planner needs no LLM"))
    for turns in (["每天做订单对账并找出少收的款项"], ["每天做订单对账并找出少收的款项", "请给我流程设计和模块清单"]):
        request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=t) for t in turns])
        result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
        assert result["manifest_requirements"] == turns[0]
        assert build_solution_manifest(catalogue, result["manifest_requirements"]) == result["manifest_draft"]
        steps = result["manifest_draft"]["steps"]
        assert len(steps) == 4 and steps[0]["action"] == turns[0]
        assert all(step["action"].startswith("小X建议") for step in steps[1:])
        assert "订单编号" in steps[2]["action"] and "未匹配" in steps[3]["action"]
        assert "MXE1-" not in result["content"] and "领取本方案对应的企业邀请码" in result["content"]
        assert "对账专员" not in result["content"]


def test_long_or_ambiguous_workflow_never_silently_truncated():
    assert requests_workflow("请列出各步骤要用哪些MOD")
    assert not requests_workflow("订单对账怎么做？买断多少钱？能试跑吗？")
    assert workflow_actions("请设计流程：输入数据 → 导出表格") == ["输入数据", "导出表格"]
    with pytest.raises(WorkflowTooLarge):
        workflow_actions(" → ".join(f"动作{x}" for x in range(33)))
    with pytest.raises(CatalogLookupUnavailable):
        build_solution_manifest(None, "加工物料")


def test_trust_rotation_and_ambiguous_release_fail_closed(catalogue, monkeypatch, tmp_path):
    from app.infrastructure.mods import trusted_keys

    paths = tmp_path / "packages.json"
    original = paths.read_text()
    index = json.loads(original)
    index["packages"].append({**index["packages"][0], "sha256": "a" * 64})
    paths.write_text(json.dumps(index))
    with pytest.raises(CatalogLookupUnavailable):
        build_solution_manifest(catalogue, "WMS 仓储管理")

    paths.write_text(original)
    monkeypatch.setattr(trusted_keys, "TRUSTED_MOD_PUBLIC_KEYS_PEM", ())
    result = build_solution_manifest(catalogue, "WMS 仓储管理")
    assert result["steps"][0]["items"][0]["status"] == "pending_custom"
