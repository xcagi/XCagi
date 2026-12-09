import asyncio
import hashlib
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
            ("finance-test", "FMS 财务管理", {"mod_category": "system", "tags": ["逐单核对实收差额"]}),
            ("procurement-test", "采购管理", {"mod_category": "system"}),
            ("service-test", "客服专员", {"artifact": "employee_pack"}),
            ("apparel-test", "服装电商", {"industry": {"id": "服装电商"}}),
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
                               is_public=True, compliance_status="approved",
                               price={"xcagi-wms": 1000, "finance-test": 1200, "procurement-test": 800,
                                      "service-test": 500, "apparel-test": 100}.get(mid, 0),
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
async def test_public_goal_and_followup_use_semantic_planner_without_issuing_codes(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    from modstore_server.solution_manifest import planning_sources

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    for turns in (["每天做订单对账并找出少收的款项"], ["每天做订单对账并找出少收的款项", "请给我流程设计和模块清单"]):
        plan = {"context_sources": list(range(1, len(planning_sources(turns)) + 1)), "steps": [
            {"action": "准备订单和实收记录", "input": "订单及回款明细", "output": "标准化数据",
             "acceptance": "订单编号完整", "search_terms": ["订单明细"], "sources": [1], "requires": []},
            {"action": "按订单编号计算应收实收差额", "input": "标准化数据", "output": "差额清单",
             "acceptance": "金额计算正确", "search_terms": ["对账专员"], "sources": [1], "requires": [1]},
            {"action": "标出未匹配记录并登记处理结果", "input": "差额清单", "output": "异常清单",
             "acceptance": "异常有处理结果", "search_terms": ["异常登记"], "sources": [1], "requires": [2]},
        ]}
        dispatch = AsyncMock(return_value={"ok": True, "finish_reason": "stop",
                                          "content": json.dumps(plan, ensure_ascii=False)})
        monkeypatch.setattr(facade, "chat_dispatch", dispatch)
        request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=t) for t in turns])
        result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
        assert all(turn in result["manifest_requirements"] for turn in turns)
        assert result["answer_source"] == "semantic_solution"
        assert build_solution_manifest(catalogue, result["manifest_requirements"]) == result["manifest_draft"]
        steps = result["manifest_draft"]["steps"]
        assert len(steps) == 3
        assert "订单编号" in steps[1]["action"] and "未匹配" in steps[2]["action"]
        assert "MXE1-" not in result["content"] and "领取本方案对应的企业邀请码" in result["content"]
        dispatch.assert_awaited_once()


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


# A real customer does not need to know the implementation's trigger words.
CUSTOMER_QUESTION = (
    "我开了一家服装电商公司，有20个员工、3个网店和一个仓库。"
    "现在订单、库存、采购、财务都是分开管理的，经常出现库存对不上、发货错误、利润算不清楚的问题。"
    "客服每天也有很多重复工作。\n\n"
    "我想把这些业务统一起来，尽可能交给AI员工处理，你们能帮我设计一套方案吗？预算1万元左右。"
)


def _semantic_fixture(questions):
    from modstore_server.solution_manifest import planning_sources

    count = len(planning_sources(questions))
    steps = []
    for index, (action, terms) in enumerate((
        ("复用已有ERP接收三个网店订单，核对库存和出货", ["WMS 仓储管理"]),
        ("核对采购需求和收货", ["采购管理"]),
        ("汇总收入、成本和利润", ["finance-test"]),  # The source catalog also contains an FMS with this display name.
        ("将重复咨询交给对应岗位，异常转人工", ["客服专员"]),
        ("核对服装电商专属需求与已有模块的差异", ["服装电商"]),
    ), 1):
        steps.append({
            "action": action, "input": "脱敏业务数据", "output": "经核对的处理清单",
            "acceptance": "逐项核对业务结果并确认异常", "search_terms": terms,
            "sources": [min(index, count)], "requires": [index - 1] if index > 1 else [],
        })
    return {"steps": steps, "context_sources": list(range(1, count + 1))}


@pytest.mark.asyncio
async def test_natural_enterprise_solution_and_budget_revision_round_trip(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    from modstore_server.solution_manifest import requests_enterprise_plan

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    revision = "我的预算只有5000元了，帮我重新设计。"
    assert requests_workflow(CUSTOMER_QUESTION)
    assert requests_enterprise_plan(revision, [CUSTOMER_QUESTION])
    assert not requests_enterprise_plan("标准软件多少钱？", [CUSTOMER_QUESTION])

    for turns, budget in (([CUSTOMER_QUESTION], "10,000 元"), ([CUSTOMER_QUESTION, revision], "5,000 元")):
        dispatch = AsyncMock(return_value={
            "ok": True, "finish_reason": "stop",
            "content": json.dumps(_semantic_fixture(turns), ensure_ascii=False),
        })
        monkeypatch.setattr(facade, "chat_dispatch", dispatch)
        request = CorpChatDTO(page_id="solutions", messages=[
            ButlerMessageDTO(role="user", content=turn) for turn in turns
        ])
        response = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
        draft = response["manifest_draft"]
        submitted = response["manifest_requirements"]
        assert build_solution_manifest(catalogue, submitted) == draft
        from modstore_server.enterprise_solution_manifest import SolutionManifest
        SolutionManifest.model_validate(draft)
        assert len(draft["steps"]) == 5
        ready = {item["package_id"] for step in draft["steps"] for item in step["items"] if item["status"] == "ready"}
        assert {"xcagi-wms", "finance-test", "procurement-test", "service-test", "apparel-test"} <= ready
        assert "3个网店" in submitted and "利润算不清楚" in submitted
        assert "验收：" in submitted and "前置环节：" in submitted
        assert f"您的预算是 {budget}" in response["content"]
        assert "商品标价合计 3,600 元，共 5 件" in response["content"]
        assert "领取本方案对应的企业邀请码" in response["content"] and "MXE1-" not in response["content"]
        assert "请核对是否可用现有配置" not in response["content"]
        assert "小X会核实现有软件能做哪些事" in response["content"]
        assert "验收标准：" in response["content"]
        assert "需求依据：" not in response["content"]
        if len(turns) == 2:
            assert "已超过预算" in response["content"] and revision in submitted
        else:
            assert "要等正式报价确认" in response["content"]
        dispatch.assert_awaited_once()


def test_semantic_plan_rejects_missing_source_invalid_dependencies_and_partial_text():
    from modstore_server.solution_manifest import semantic_requirements

    questions = [CUSTOMER_QUESTION]
    data = _semantic_fixture(questions)
    data["context_sources"] = []
    data["steps"] = data["steps"][:1]
    with pytest.raises(ValueError, match="遗漏"):
        semantic_requirements(questions, json.dumps(data))
    data = _semantic_fixture(questions)
    data["steps"][0]["requires"] = [1]
    with pytest.raises(ValueError, match="引用"):
        semantic_requirements(questions, json.dumps(data))
    with pytest.raises(ValueError):
        semantic_requirements(questions, "预算1万可行，建议分阶段验收。")


@pytest.mark.asyncio
async def test_incomplete_enterprise_plan_retries_without_publishing_generic_answer(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    from fastapi import HTTPException

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    dispatch = AsyncMock(return_value={"ok": True, "finish_reason": "stop", "content": "建议分阶段实施。"})
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=CUSTOMER_QUESTION)])
    with pytest.raises(HTTPException) as error:
        await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    assert error.value.status_code == 503
    assert dispatch.await_count == 2


@pytest.mark.asyncio
async def test_model_semantic_intent_routes_implicit_enterprise_request(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    from modstore_server.solution_manifest import requests_enterprise_plan

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    question = "三个网店各用不同的单据，仓库和会计对不上数，我希望所有部门可以接起来。"
    assert not requests_enterprise_plan(question)
    dispatch = AsyncMock(side_effect=[
        {"ok": True, "finish_reason": "stop", "content": '{"intent":"enterprise_plan"}'},
        {"ok": True, "finish_reason": "stop", "content": json.dumps(_semantic_fixture([question]), ensure_ascii=False)},
    ])
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    assert result["manifest_draft"]["steps"]
    assert question in result["manifest_requirements"]
    assert '{"intent":"enterprise_plan"}' not in result["content"]
    assert dispatch.await_count == 2


@pytest.mark.asyncio
async def test_insufficient_requirement_asks_one_question_without_fake_manifest(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    dispatch = AsyncMock(return_value={
        "ok": True, "finish_reason": "stop",
        "content": json.dumps({"clarifying_question": "您最希望先解决哪一项业务问题？"}, ensure_ascii=False),
    })
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[
        ButlerMessageDTO(role="user", content="帮我制定企业解决方案")
    ])
    result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    assert result["content"] == "您最希望先解决哪一项业务问题？"
    assert "manifest_draft" not in result
    dispatch.assert_awaited_once()



@pytest.mark.parametrize("technical_question", [
    "请您核对是否需要定制开发？",
    "您希望使用哪些模块？",
    "请客户判断软件版本兼容性？",
])
def test_planner_rejects_technical_decisions_delegated_to_customer(technical_question):
    from modstore_server.solution_manifest import semantic_requirements

    with pytest.raises(ValueError, match="技术选型和核验由小X负责"):
        semantic_requirements([CUSTOMER_QUESTION], json.dumps({"clarifying_question": technical_question}))
    data = _semantic_fixture([CUSTOMER_QUESTION])
    data["steps"][0]["action"] = technical_question
    with pytest.raises(ValueError, match="技术选型和核验由小X负责"):
        semantic_requirements([CUSTOMER_QUESTION], json.dumps(data))


def test_public_solution_distinguishes_verified_items_from_company_owned_gaps():
    from modstore_server.solution_manifest import workflow_reply

    action = "能力：库存管理；工作：同步网店库存；输入：订单；产出：库存表；验收：库存差额为零；前置环节：无；需求依据：1"
    draft = {"steps": [{"action": action, "items": [
        {"kind": "custom", "status": "pending_custom", "name": "三店库存同步"},
    ]}]}
    reply = workflow_reply(draft)
    assert "**1. 同步网店库存**" in reply
    assert "输入：订单" in reply and "验收标准：库存差额为零" in reply
    assert "需求依据：" not in reply and "能力：库存管理" not in reply
    assert "待核实的功能：三店库存同步" in reply
    assert "需要另外配置或开发的部分会写入正式报价" in reply
    assert "供您决定是否授权实施" in reply
    assert "请核对是否可用现有配置" not in reply


@pytest.mark.asyncio
async def test_technical_handoff_is_replanned_before_client_receives_it(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    dispatch = AsyncMock(side_effect=[
        {"ok": True, "finish_reason": "stop", "content": json.dumps(
            {"clarifying_question": "请您核对是否需要定制开发？"}, ensure_ascii=False)},
        {"ok": True, "finish_reason": "stop", "content": json.dumps(
            _semantic_fixture([CUSTOMER_QUESTION]), ensure_ascii=False)},
    ])
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[
        ButlerMessageDTO(role="user", content=CUSTOMER_QUESTION)
    ])
    reply = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    assert dispatch.await_count == 2
    assert reply["manifest_draft"]["steps"]
    assert "请您核对是否需要定制开发" not in reply["content"]


# Exact customer wording from the failed production screenshot, plus the
# factory sample. Neither may reach the legacy delimiter parser.
SCREENSHOT_QUESTION = (
    "我做服装电商的，有3家网店、20个员工和一个仓库，"
    "想让AI帮我管订单、库存、采购、财务和客服。预算1万，"
    "你帮我设计一套适合我们公司的方案，需要买哪些模块和AI员工？"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    SCREENSHOT_QUESTION,
    "我开了一家食品加工厂，有50个员工，主要做采购、生产、质检、仓储和销售。现在都是用Excel管理，经常出错。我想用AI管理整个工厂，预算2万，你帮我出一套方案。",
    "三家网店需要把订单、采购、库存和财务连起来，需要买哪些模块？",
])
async def test_every_public_planning_signal_uses_semantic_planner(catalogue, monkeypatch, question):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_manifest as planner

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    monkeypatch.setattr(planner, "workflow_actions", lambda *_: pytest.fail("public plan used raw splitter"))
    assert planner.requests_workflow(question)
    dispatch = AsyncMock(return_value={"ok": True, "finish_reason": "stop",
                                      "content": json.dumps(_semantic_fixture([question]), ensure_ascii=False)})
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    assert result["answer_source"] == "semantic_solution"
    assert question.split("。")[0] in result["manifest_requirements"]
    assert len(result["manifest_draft"]["steps"]) == 5
    assert "1. 我做服装电商的" not in result["content"]
    assert "2. 有3家网店" not in result["content"]
    if question == SCREENSHOT_QUESTION:
        assert "您的预算是 10,000 元" in result["content"]
    dispatch.assert_awaited_once()


@pytest.mark.parametrize("background", ["我做服装电商的", "有3家网店", "20个员工和一个仓库", "预算1万"])
def test_model_cannot_turn_company_background_into_installation_step(background):
    from modstore_server.solution_manifest import semantic_requirements

    plan = _semantic_fixture([SCREENSHOT_QUESTION])
    plan["steps"][0]["action"] = background
    with pytest.raises(ValueError, match="企业背景或预算不能作为实施步骤"):
        semantic_requirements([SCREENSHOT_QUESTION], json.dumps(plan, ensure_ascii=False))


@pytest.mark.parametrize(("requirement", "expected"), [
    ("预算1万", "10000"),
    ("预算2万，你帮我出一套方案", "20000"),
    ("预算1万元左右。预算也降到5000元了", "5000"),
    ("预算2万元，预算也降到1万了", "10000"),
    ("预算5000", "5000"),
])
def test_budget_shorthand_and_revision(requirement, expected):
    from decimal import Decimal
    from modstore_server.solution_manifest import _budget_amount

    assert _budget_amount(requirement) == Decimal(expected)


@pytest.mark.parametrize(("revision", "expected"), [
    ("预算上限5000元。", "5000"), ("预算从1万元降到5000元。", "5000"),
    ("预算1万5千元。", "15000"), ("预算1.5万元。", "15000"), ("预算上限0元。", "0"),
    ("设备报价9000元。", "10000"), ("预算待定，设备报价9000元。", None),
    ("预算5000到8000元。", None), ("预算从1万元降到待定。", None),
    ("预算调整为￥5,000元，设备报价8000元。", "5000"),
])
def test_latest_customer_budget_supersedes_earlier_value(revision, expected):
    from decimal import Decimal
    from modstore_server.solution_manifest import _budget_amount
    source = "客户原始需求：\n> 1. 预算1万元。\n> 2. " + revision + "\n【待确认实施步骤】\n预算999元"
    assert _budget_amount(source) == (None if expected is None else Decimal(expected))


def test_verified_catalogue_cost_compares_with_latest_budget(catalogue):
    from decimal import Decimal
    from modstore_server.solution_manifest import _public_manifest_costs
    catalogue.query(CatalogItem).filter_by(pkg_id="xcagi-wms").one().price = Decimal("5000")
    catalogue.commit()
    manifest = build_solution_manifest(catalogue, "WMS 仓储管理")
    for revision in ["预算上限5000元。", "预算从1万元降到5000元。", "预算上限0元。"]:
        lines, _, _ = _public_manifest_costs(catalogue, manifest, "预算1万元。"+revision)
        assert "8,000 元" in " ".join(lines) and "已超过预算" in " ".join(lines)
    lines, _, _ = _public_manifest_costs(catalogue, manifest, "预算1万元。预算待定。")
    assert "最新预算待核实" in " ".join(lines)
    assert "您的预算是" not in " ".join(lines)


def test_semantic_composition_keeps_multiple_system_mods_and_explicit_gap(catalogue):
    from modstore_server.solution_manifest import semantic_requirements, workflow_reply

    questions = ["打通仓库、采购和财务，再按公司规则生成利润分析。"]
    plan = {"context_sources": [], "steps": [{
        "action": "关联入库、采购和财务记录，按利润规则汇总",
        "input": "采购单、库存流水及财务明细", "output": "利润分析表",
        "acceptance": "每笔记录可追溯，合计金额一致",
        "search_terms": ["xcagi-wms", "procurement-test", "finance-test", "客户利润计算规则"],
        "sources": [1], "requires": [],
    }]}
    requirements = semantic_requirements(questions, json.dumps(plan, ensure_ascii=False))
    draft = build_solution_manifest(catalogue, requirements)
    items = draft["steps"][0]["items"]
    assert [item["package_id"] for item in items if item["status"] == "ready"] == [
        "xcagi-wms", "procurement-test", "finance-test",
    ]
    assert items[-1] == {"kind": "custom", "status": "pending_custom", "name": "客户利润计算规则"}
    reply = workflow_reply(draft, db=catalogue, requirements=requirements)
    assert "可供选用：WMS 仓储管理" in reply and "待核实的功能：客户利润计算规则" in reply
    assert "3,000 元" in reply
    assert "MXE1-" not in reply


def test_public_capability_terms_resolve_to_baseline_release_or_review(catalogue, monkeypatch, tmp_path):
    from modstore_server import solution_capabilities as caps
    from modstore_server.enterprise_solution_manifest import SolutionManifest
    from modstore_server.solution_manifest import build_manifest, semantic_requirements, workflow_reply

    monkeypatch.setattr(caps, "_host_source_root", lambda: tmp_path)
    candidates, _ = caps.public_planning_catalog(catalogue)
    # Registry metadata can change ahead of its signed release.
    candidates["finance-test"]["tags"].append("尚未发布的新算法")
    candidates["finance-shadow"] = {**candidates["finance-test"], "id": "finance-shadow", "tags": []}
    suggestions = caps.configuration_term_index(candidates, {})
    assert suggestions["逐单核对实收差额"] == "finance-test"
    assert suggestions["试验读取"] is None
    steps = [
        ["商品档案", "基础库存"],       # Ordinary ERP scope.
        ["finance-test", "库存台账"],  # Explicit ID selects the signed release.
        ["试验读取"],                  # Both table readers declare this capability.
        ["尚未发布的新算法"],          # This label exists only in planning metadata.
        ["跨店库存实时同步"],          # Specific integration, beyond the standard ledger.
        ["逐单核对实收差额"],          # A tag alone can suggest but never bind a product.
        ["FMS 财务管理"],             # A source-only homonym also makes the name ambiguous.
    ]
    plan = {"context_sources": [], "steps": [{
        "action": "核对经办记录", "input": "业务明细", "output": "核对记录", "acceptance": "记录一致",
        "search_terms": terms, "sources": [1], "requires": [],
    } for terms in steps]}
    requirements = semantic_requirements(["同步业务记录并核对差额"], json.dumps(plan, ensure_ascii=False))
    draft = build_manifest(catalogue, requirements, candidates=candidates)
    SolutionManifest.model_validate(draft)
    assert [item["package_id"] for step in draft["steps"] for item in step["items"]
            if item["status"] == "ready"] == ["finance-test"]
    assert draft["steps"][0]["items"][0]["name"] == "复用标准版轻量 ERP（产品档案、基础库存）"
    assert [item["status"] for item in draft["steps"][1]["items"]] == ["ready"]
    assert [step["items"][0]["name"] for step in draft["steps"][2:]] == [terms[0].casefold() for terms in steps[2:]]
    details = workflow_reply(draft)
    assert "标准版基础能力：产品档案、基础库存" in details
    assert "待核实的功能：复用标准版" not in details


def test_public_capability_projection_does_not_offer_private_or_source_only_install(catalogue, monkeypatch, tmp_path):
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
        (directory / "manifest.json").write_text(json.dumps({
            "id": mid, "artifact": "mod", "name": mid, "version": "1.0.0",
            "scope": scope, "public_listing": public, "mod_category": "system",
        }), encoding="utf-8")
    monkeypatch.setattr(caps, "_host_source_root", lambda: root)
    question = "请设计库存采购财务方案"
    context = caps.public_capability_context(catalogue, [question])
    candidates = {item["id"]: item for item in context["candidates"]}
    assert {"xcagi-wms", "finance-test", "procurement-test", "source-only"} <= candidates.keys()
    assert not {"private-hide", "account-secret", "unpublished-secret"} & candidates.keys()
    assert "尚未核实可交付" in candidates["source-only"]["source"]
    plan = {"context_sources": [], "steps": [{
        "action": "同步订单与库存", "input": "订单", "output": "库存表",
        "acceptance": "记录一致", "search_terms": ["source-only"],
        "sources": [1], "requires": [],
    }]}
    requirements = semantic_requirements([question], json.dumps(plan, ensure_ascii=False))
    items = build_solution_manifest(catalogue, requirements)["steps"][0]["items"]
    assert items == [{"kind": "custom", "status": "pending_custom", "name": "source-only"}]


@pytest.mark.asyncio
async def test_food_factory_summary_keeps_quote_and_all_steps(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade

    question = "食品厂有50个人，用Excel管采购、生产、质检、仓储和销售，预算2万元。请帮我设计一套方案。"
    actions = [
        "核对各岗位的单据", "登记供应商与原料批次", "导入已有表格", "设置单据审批",
        "核对采购到货", "登记每张工单的投料", "隔离待检库存", "按批次出库",
        "核对发货和收款", "设置缺货提醒", "分配岗位权限",
        "用一批原料试走从收货、生产、质检到发货的全过程",
        "核对试点中的差错", "试点通过后分批培训50名员工", "复核库存差异", "确认交付范围",
    ]
    steps = [{
        "action": action, "input": "本批次单据", "output": "业务记录",
        "acceptance": "输入批号能查到原料供应商和收货客户" if i == 11 else "每张单据均有经办人",
        "search_terms": ["autonomy-gap-analyst", "按批次核对"], "sources": [1],
        "requires": [i] if i else [],
    } for i, action in enumerate(actions)]
    response = {"steps": steps, "context_sources": [1, 2], "summary_steps": [12, 12, 14]}
    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "fixture")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    dispatch = AsyncMock(return_value={"ok": True, "finish_reason": "stop", "content": json.dumps(response)})
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    summary, appendix = result["content"].split("\n## 系统配置清单\n")
    configuration, details = appendix.split("\n## 实施明细\n")
    assert len(summary) < 500
    assert "标准基础系统" in configuration and "待确认范围" in configuration
    assert "**系统 MOD**" not in configuration and "**AI 员工**" not in configuration
    for expected in (actions[11], actions[13], steps[11]["acceptance"], "20,000 元", "3,000 元",
                     "999 元起", "商品费用待核实", "正式报价", "AI 使用费另计", "查看方案与报价"):
        assert expected in summary
    assert "商品标价合计" not in summary and "已超过预算" not in summary
    assert "验收标准：" not in summary and actions[0] not in summary
    assert all(f"**{i}. {action}**" in details for i, action in enumerate(actions, 1))
    assert details.count("需要另外配置或开发的部分") == 1
    assert "autonomy-gap-analyst" not in result["content"]
    assert "autonomy-gap-analyst" in result["manifest_requirements"]
    assert build_solution_manifest(catalogue, result["manifest_requirements"]) == result["manifest_draft"]
    dispatch.assert_awaited_once()


@pytest.mark.parametrize("refs", [None, [], [0], [True], [99], [1, 2, 3, 4]])
def test_optional_display_references_cannot_invalidate_a_complete_plan(refs):
    from modstore_server.solution_manifest import parse_semantic_plan

    plan = _semantic_fixture([CUSTOMER_QUESTION])
    source, _ = parse_semantic_plan([CUSTOMER_QUESTION], json.dumps(plan))
    plan["summary_steps"] = refs
    assert parse_semantic_plan([CUSTOMER_QUESTION], json.dumps(plan)) == (source, ())


def test_real_zero_price_is_distinct_from_empty_match(catalogue):
    from modstore_server.solution_manifest import parse_semantic_plan, workflow_reply

    question = "设计订单对账方案"
    plan = _semantic_fixture([question])
    first_step = {**plan["steps"][0], "search_terms": ["对账专员"]}
    plan["steps"] = [first_step, {**first_step, "requires": [1]}]
    requirements, summary_steps = parse_semantic_plan([question], json.dumps(plan, ensure_ascii=False))
    draft = build_solution_manifest(catalogue, requirements)
    text = workflow_reply(draft, db=catalogue, requirements=requirements, summary_steps=summary_steps)
    summary, appendix = text.split("\n## 系统配置清单\n")
    configuration, details = appendix.split("\n## 实施明细\n")
    assert "对账专员" in configuration and "0 元" in configuration
    assert "商品标价合计 0 元，共 1 件" in summary and "商品费用待核实" not in summary
    assert "您的预算" not in summary and "/market/catalog/" not in summary
    assert details.count("/market/catalog/") == 1


def test_customer_view_preserves_batch_codes_and_service_terms(catalogue):
    from modstore_server.solution_manifest import parse_semantic_plan, workflow_reply

    question = "帮我做质检方案，也想了解试用。"
    plan = {"context_sources": [], "steps": [{
        "action": "用autonomy-gap-analyst核对批次LOT-010", "input": "批号", "output": "报告",
        "acceptance": "能查到LOT-010", "search_terms": ["autonomy-gap-analyst"], "requires": [], "sources": [1],
    }]}
    requirements, refs = parse_semantic_plan([question], json.dumps(plan))
    draft = build_solution_manifest(catalogue, requirements)
    reply = workflow_reply(draft, db=catalogue, requirements=requirements, summary_steps=refs,
                           commercial_terms="试用服务的具体条款")
    summary, details = reply.split("\n## 实施明细\n")
    assert "autonomy-gap-analyst" not in reply and "LOT-010" in summary
    assert "查看官方收费和服务条款" in summary and "试用服务的具体条款" in details



def test_configuration_selects_real_system_and_separates_unpublished_candidates(catalogue, monkeypatch, tmp_path):
    from modstore_server import solution_capabilities as caps
    from modstore_server.solution_manifest import semantic_requirements, workflow_reply

    root = tmp_path / "configuration-source"
    (root / "config").mkdir(parents=True)
    (root / "config" / "industry_baseline.json").write_text(json.dumps({
        "system_mod_ids": ["xcagi-wms", "xcagi-mes", "xcagi-qms"],
        "onboarding_open_industry_ids": ["食品制造"],
        "industry_packages": {"食品制造": {"mod_id": "food-beverage-industry", "product_name": "食品饮料制造行业包"}},
    }), encoding="utf-8")
    (root / "config" / "industry_presets.json").write_text(json.dumps({
        "company_industry_catalog": {"options": [{"id": "食品制造", "name": "食品与饮料制造", "aliases": ["食品加工"]}]},
    }), encoding="utf-8")
    for pid, name, visible in (("xcagi-mes", "MES 生产执行管理", True), ("xcagi-qms", "QMS 质量管理", False)):
        path = root / "mods" / pid
        path.mkdir(parents=True)
        (path / "manifest.json").write_text(json.dumps({
            "id": pid, "name": name, "artifact": "mod", "scope": "global",
            "public_listing": visible, "version": "1.0.0",
        }), encoding="utf-8")
    monkeypatch.setattr(caps, "_host_source_root", lambda: root)
    question = "食品厂的生产仓储和批次追溯方案"
    plan = {"context_sources": [], "steps": [{
        "action": "登记生产批次并核对库存", "input": "工单和库存", "output": "批次记录",
        "acceptance": "批次与库存一致",
        "search_terms": ["仓储管理", "生产管理", "食品加工", "自有配方规则"],
        "sources": [1], "requires": [],
    }]}
    requirements = semantic_requirements([question], json.dumps(plan))
    manifest = build_solution_manifest(catalogue, requirements)
    ready = [item for item in manifest["steps"][0]["items"] if item["status"] == "ready"]
    assert [item["package_id"] for item in ready] == ["xcagi-wms"]
    text = workflow_reply(manifest, db=catalogue, requirements=requirements)
    config = text.split("\n## 系统配置清单\n")[1].split("\n## 实施明细\n")[0]
    assert "WMS 仓储管理" in config and "1,000 元" in config
    assert "MES 生产执行管理 · 现有配置候选" in config
    assert "食品饮料制造行业包 · 现有配置候选" in config
    assert "QMS 质量管理" not in config
    assert "自有配方规则" in config
    summary, details = config.split("### 配置明细")
    assert "标准版自带" in summary and "WMS 仓储管理" in summary and "工期参考" in summary
    assert "已核验可选模块或员工 1 项" in summary and "已匹配现有候选 2 项" in summary
    assert "有 1 项业务能力需核实覆盖范围" in summary and "自有配方规则" not in summary
    assert "**待核实的业务能力**" in details and "自有配方规则" in details
    assert "**定制 MOD**" not in details and "**基础 MOD**" not in details
    assert config.count("/market/catalog/") == 1
    assert build_solution_manifest(catalogue, requirements) == manifest


@pytest.mark.asyncio
async def test_enterprise_body_progresses_during_private_planning(catalogue, monkeypatch):
    from modstore_server import agent_butler_api as facade
    from modstore_server import agent_butler_api_merged as routes

    from modstore_server import solution_capabilities

    catalog_reads = []
    original_catalog = solution_capabilities.public_planning_catalog

    def read_catalog(db):
        catalog_reads.append(db)
        return original_catalog(db)

    monkeypatch.setattr(solution_capabilities, "public_planning_catalog", read_catalog)
    question = "请帮我设计一套仓库和订单核对方案"
    plan = _semantic_fixture([question])
    steps = plan["steps"][:3]
    steps[0]["search_terms"] = ["private-lookup-id"]
    allow_second = asyncio.Event()
    allow_finish = asyncio.Event()
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))

    async def planning_stream(provider, **kwargs):
        assert kwargs["response_format"] == {"type": "json_object"}
        kwargs["on_reasoning"]("内部规划说明不得发送给客户")
        yield {"type": "delta", "delta": '{"summary_steps":[1,2,3],"context_sources":[1],"steps":['}
        yield {"type": "delta", "delta": json.dumps(steps[0], ensure_ascii=False) + ","}
        await allow_second.wait()
        yield {"type": "delta", "delta": json.dumps(steps[1], ensure_ascii=False) + ","}
        await allow_finish.wait()
        yield {"type": "delta", "delta": json.dumps(steps[2], ensure_ascii=False) + "]}"}
        yield {"type": "finish", "finish_reason": "stop"}

    monkeypatch.setattr(facade, "chat_dispatch_stream", planning_stream)
    updates = asyncio.Queue()
    task = asyncio.create_task(routes._public_planned_answer(
        catalogue, [question], False, lambda _phase: None, updates.put_nowait, lambda: pytest.fail("unexpected reset"),
    ))
    try:
        first = await asyncio.wait_for(updates.get(), 2)
        assert steps[0]["action"] in first
        assert "您可以这样验收" not in first and not task.done()
        allow_second.set()
        second = await asyncio.wait_for(updates.get(), 2)
        assert "您可以这样验收" in second and not task.done()
        allow_finish.set()
        result = await asyncio.wait_for(task, 5)
        shown = first + second + updates.get_nowait()
        assert "后续安排" in shown and result["content"].startswith(shown)
        assert not any(value in shown for value in ("private-lookup-id", "内部规划", "summary_steps", "search_terms", "catalog_items"))
        assert result["manifest_draft"]["steps"]
        assert list(catalog_reads) == [catalogue]
        assert "系统配置清单" in result["content"] and "配置明细" in result["content"]
        assert updates.empty()
    finally:
        allow_second.set()
        allow_finish.set()
        await task


def test_plan_preview_supports_only_covered_complete_steps():
    from modstore_server.solution_manifest import streaming_workflow_intro

    questions = ["核对订单。", "核对库存。"]
    step = _semantic_fixture(questions)["steps"][0]
    header = '{"summary_steps":[1],"context_sources":[],"steps":['
    raw_step = json.dumps(step, ensure_ascii=False)
    assert not streaming_workflow_intro(questions, header + raw_step)
    covered = header.replace('"context_sources":[]', '"context_sources":[2]')
    assert not streaming_workflow_intro(questions, covered + raw_step[:-1])
    assert step["action"] in streaming_workflow_intro(questions, covered + raw_step)


@pytest.mark.asyncio
async def test_discarded_enterprise_attempt_clears_reviewed_prefix(monkeypatch):
    from modstore_server import agent_butler_api as facade
    from modstore_server import agent_butler_api_merged as routes
    from modstore_server import solution_capabilities

    question = "设计仓库对账方案"
    step = _semantic_fixture([question])["steps"][0]
    clarification = "您用什么字段关联订单和入库单？"
    attempts = 0

    async def provider(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            yield {"type": "delta", "delta": '{"summary_steps":[1],"context_sources":[],"steps":['}
            yield {"type": "delta", "delta": json.dumps(step, ensure_ascii=False) + ","}
            yield {"type": "finish", "finish_reason": "length"}
        else:
            yield {"type": "delta", "delta": json.dumps({"clarifying_question": clarification}, ensure_ascii=False)}
            yield {"type": "finish", "finish_reason": "stop"}

    monkeypatch.setattr(solution_capabilities, "public_planning_catalog", lambda *_: ({}, False))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "model", "", None))
    monkeypatch.setattr(facade, "chat_dispatch_stream", provider)
    seen = []
    result = await routes._public_planned_answer(None, [question], False, lambda *_: None,
                                                 seen.append, lambda: seen.append(None))
    assert len(seen) == 2 and step["action"] in seen[0] and seen[1] is None
    assert result == {"success": True, "content": clarification, "message": clarification}
    assert attempts == 2


@pytest.mark.asyncio
async def test_public_proposal_keeps_unsigned_market_candidate_in_configuration_only(catalogue, monkeypatch):
    import modstore_server.agent_butler_api as facade
    from modstore_server import solution_capabilities as caps

    monkeypatch.setattr(caps, "_host_source_root", lambda: None)
    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    plan = {"context_sources": [], "steps": [{
        "action": "核对采购订单并归档", "input": "采购单", "output": "归档记录", "acceptance": "可按单号查看",
        "search_terms": ["采购订单", "unsigned-old", "自有归档规则"], "sources": [1], "requires": [],
    }]}
    dispatch = AsyncMock(return_value={"ok": True, "finish_reason": "stop", "content": json.dumps(plan)})
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    request = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content="请设计采购归档方案")])
    result = await butler_corp_chat(SimpleNamespace(), request, db=catalogue, authorization=None)
    prompt = json.loads(dispatch.await_args.kwargs["messages"][1]["content"])["capability_candidates"]
    assert "unsigned-old" in {row["id"] for row in prompt["candidates"]}
    assert "采购订单" in prompt["standard_erp_capabilities"]
    configuration = result["content"].split("\n## 系统配置清单\n")[1].split("\n## 实施明细\n")[0]
    assert "未签名归档 · 现有配置候选" in configuration and "本次可复用：采购订单" in configuration
    assert "**待核实的业务能力**\n- 自有归档规则" in configuration
    assert "/market/catalog/" not in configuration
    assert all("package_id" not in item for step in result["manifest_draft"]["steps"] for item in step["items"])
    assert build_solution_manifest(catalogue, result["manifest_requirements"]) == result["manifest_draft"]


def test_qualified_live_planner_terms_suggest_systems_without_quoting(catalogue, monkeypatch):
    from modstore_server import solution_capabilities as caps
    from modstore_server.solution_manifest import build_manifest, semantic_requirements

    monkeypatch.setattr(caps, "_host_source_root", lambda: None)
    candidates = {
        pid: {"id": pid, "name": name, "type": "system", "tags": []}
        for pid, name in (("xcagi-wms", "WMS 仓储管理"), ("xcagi-mes", "MES 生产管理"), ("xcagi-qms", "QMS 质量管理"))
    }
    terms = ["WMS库存盘点", "MES生产工单", "QMS来料检验", "MES 来料检验", "WMS自有温控接口", "SCM补货计划"]
    plan = {"context_sources": [], "steps": [{
        "action": "核对食品厂仓储、车间与质检能力", "input": "现有台账", "output": "配置方案", "acceptance": "逐项核对",
        "search_terms": terms, "sources": [1], "requires": [],
    }]}
    requirements = semantic_requirements(["请设计仓储、车间和来料检验方案"], json.dumps(plan))
    manifest = build_manifest(catalogue, requirements, candidates=candidates)
    # The fixture includes a signed WMS. A combined phrase alone is advisory.
    assert all("package_id" not in item for step in manifest["steps"] for item in step["items"])
    configuration = "\n".join(caps._configuration_lines(manifest, {}, {}, candidates=candidates))
    for row in candidates.values():
        assert row["name"] + " · 现有配置候选" in configuration
    unresolved = configuration.partition("**待核实的业务能力**")[2]
    assert all(term.casefold() in unresolved for term in terms[3:])
    assert all(term.casefold() not in unresolved for term in terms[:3])
    assert "/market/catalog/" not in configuration


def test_explicit_employee_survives_omission_from_live_planner_terms(catalogue, monkeypatch):
    from modstore_server import solution_capabilities as caps
    from modstore_server.solution_manifest import build_manifest, semantic_requirements, workflow_reply

    monkeypatch.setattr(caps, "_host_source_root", lambda: None)
    employee = {"id": "excel-generate-employee", "name": "Excel 生成员", "type": "employee", "tags": []}
    candidates = {employee["id"]: employee}
    task = {"action": "整理业务数据", "input": "台账", "output": "清单", "acceptance": "数据一致",
            "search_terms": ["冷链采集接口"], "sources": [1], "requires": []}
    plan = json.dumps({"context_sources": [], "steps": [task]})
    requirements = semantic_requirements(["还想用 Excel 生成员出表，同时评估冷链采集接口"], plan)
    draft = build_manifest(catalogue, requirements, candidates=candidates)
    text = workflow_reply(draft, db=catalogue, requirements=requirements, candidates=candidates)
    assert "Excel 生成员 · 您点名的岗位" in text and "完整模块与岗位目录暂未载入" in text
    assert all("package_id" not in item for step in draft["steps"] for item in step["items"])
    assert caps._requested_employee_ids("想用Excel生成员出表。后来决定不用Excel生成员", candidates) == set()
    assert caps._requested_employee_ids("已有 Excel 生成员，想用其他岗位", candidates) == set()
    duplicate = {**employee, "id": "other-workbook"}
    assert not caps._requested_employee_ids("请用 Excel 生成员", {**candidates, duplicate["id"]: duplicate})


@pytest.mark.parametrize(("registry_title", "source_title", "expected"), [
    ("来料验收员", "物料检验员", "来料验收员"),
    ("service-test", "物料检验员", "物料检验员"),
    ("service-test", None, "岗位名称待核实的 AI 员工"),
])
def test_public_employee_name_in_configuration(catalogue, monkeypatch, registry_title, source_title, expected):
    from modstore_server import solution_capabilities as caps

    pid = "service-test"
    item = catalogue.query(CatalogItem).filter_by(pkg_id=pid).one()
    item.name = pid
    catalogue.flush()
    store = caps.load_store(strict=True)
    record = next(entry for entry in store["packages"] if entry["id"] == pid)
    record.update(name=registry_title, employee={"label": "仅内部可见的岗位"})
    monkeypatch.setattr(caps, "load_store", lambda **_: store)
    source = {pid: {"name": source_title}} if source_title else {}
    monkeypatch.setattr(caps, "public_configuration_candidates", lambda: source)

    candidates, _ = caps.public_planning_catalog(catalogue)
    step = {"action": "能力：service-test；工作：安排验收", "items": []}
    lines = caps._configuration_lines({"steps": [step]}, {}, {}, candidates=candidates)
    assert any(f"- {expected} · 现有配置候选" in line for line in lines)
    assert "仅内部可见的岗位" not in str(candidates) + str(lines)
