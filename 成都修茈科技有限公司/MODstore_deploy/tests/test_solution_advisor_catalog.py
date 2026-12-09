"""Public catalog pricing is tied to a live SQL listing and the exact public archive."""
import hashlib
import json
import re
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from modstore_server.agent_butler_api import ButlerMessageDTO, CorpChatDTO, butler_corp_chat
from modstore_server.models import CatalogItem, User
from modstore_server.solution_advisor_catalog import CatalogLookupUnavailable, advisor_catalog_items


def test_public_price_uses_current_listing_and_excludes_unavailable_packages(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    CatalogItem.__table__.create(engine)
    files = tmp_path / "files"
    files.mkdir()
    records = []
    with Session(engine) as db:
        for tag in ("ok", "private", "delisted", "pending", "missing", "internal", "hidden-manifest"):
            pid = "user-customer-service-officer" if tag == "internal" else f"inventory-{tag}"
            filename = f"{tag}.zip"
            target = files / filename
            manifest = {"id": pid, "version": "1.0.2", "name": "库存盘点", "artifact": "employee_pack"}
            if tag == "hidden-manifest":
                manifest["visibility"] = "private"
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            if tag == "missing":
                target.unlink()
            records.append({"id": pid, "version": "1.0.2", "stored_filename": filename, "sha256": digest,
                            "commerce": {"price": 999}, "visibility": "private" if tag == "private" else "public"})
            db.add(CatalogItem(pkg_id=pid, name="库存盘点", version="1.0.2", artifact="employee_pack",
                               price=19.90, stored_filename=filename, sha256=digest,
                               compliance_status="pending" if tag=="pending" else "approved",
                               is_public=tag != "delisted"))
        db.commit()
        (tmp_path / "packages.json").write_text(json.dumps({"packages":records}), encoding="utf-8")
        assert [r["pkg_id"] for r in advisor_catalog_items(db, ["库存盘点"])] == ["inventory-ok"]
        assert advisor_catalog_items(db, ["库存盘点", "多少钱"])[0]["price_cny"] == "19.90"
        item = db.query(CatalogItem).filter_by(pkg_id="inventory-ok").one()
        item.price = 0
        db.commit()
        assert advisor_catalog_items(db, ["inventory-ok"])[0]["price_cny"] == "0.00"
        assert advisor_catalog_items(db, ["海龟繁育"]) == []
        (tmp_path / "packages.json").write_text("invalid json", encoding="utf-8")
        with pytest.raises(CatalogLookupUnavailable):
            advisor_catalog_items(db, ["库存盘点"])
    engine.dispose()


@pytest.mark.asyncio
async def test_price_request_on_advisor_surface_uses_public_quote_without_model(monkeypatch):
    import modstore_server.agent_butler_api as facade
    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda key: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda request: "test")
    credentials = Mock(side_effect=AssertionError("a public price requires no model"))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content="报价多少钱？")])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    assert result["catalog_items"] == [] and "待确认" in result["content"]
    credentials.assert_not_called()


def test_catalog_failure_is_not_empty_result():
    broken = Mock()
    broken.query.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(CatalogLookupUnavailable):
        advisor_catalog_items(broken, ["库存盘点"])


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["了解本地部署和收费", "¥999 起定制和 ¥3,000 买断分别包含哪些权益？"])
async def test_official_terms_are_answered_without_market_or_model(monkeypatch, question):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    monkeypatch.setattr(catalog, "advisor_catalog_items", lambda *_: pytest.fail("unexpected market query"))
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    assert "3,000 元" in content and "999 元起" in content
    assert "客户、商品、订单与出货管理及 AI 入口" in content
    assert "验收方式和总报价" in content
    assert "不转为 AI 余额" in content and "/pricing.html" in content
    if "本地部署" in question:
        assert "客户自己的电脑" in content and "/download" in content



@pytest.mark.asyncio
@pytest.mark.parametrize("page_id", ["solutions", "home"])
@pytest.mark.parametrize("question", [
    "官网首页的播放演示和¥0免费体验在哪里？",
    "免费体验和产品演示入口",
])
async def test_public_demo_and_free_entry_do_not_require_market_or_model(monkeypatch, page_id, question):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    monkeypatch.setattr(catalog, "advisor_catalog_items", lambda *_: pytest.fail("unexpected market query"))
    body = CorpChatDTO(page_id=page_id, messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    assert "¥0" in content and "个人版不能使用企业业务模块" in content
    assert "也不能使用任何 Mod" in content and "付费 Mod 需要另购" in content
    assert "基础聊天和记忆功能" in content
    assert "验证邮箱后，如果活动还有预算" in content and "5 元 AI 额度" in content
    assert "桌面端基础功能" not in content and "工作台原图" not in content
    assert "saas-personal-free" in content and "/#home-workspace-preview" in content
    assert "播放演示" in content and "不是已通过验收的无剪辑业务演示" in content
    assert "用自己的数据试跑，还需要另行确认能否安排" in content
    assert "如果视频暂时打不开" in content
    assert "待市场目录核实" not in content and "9800" not in content


def test_public_price_summary_and_advisor_prompt_cover_official_entries():
    from modstore_server.account_license_plans import public_software_price_summary
    from modstore_server.solution_advisor_catalog import direct_software_answer
    from modstore_server.xiaoc_cs_ssot import xiaoc_system_prompt

    summary = public_software_price_summary()
    for item in (
        "3,000 元", "999 元起", "¥0", "99 元", "播放演示", "saas-personal-free",
        "saas-trial-30", "saas-permanent-standard",
    ):
        assert item in summary
    reception = xiaoc_system_prompt(mode="corp")
    assert "不像系统公告或产品说明书" in reception
    assert "先用一两句接住具体的困难" in reception
    assert "不因语气自然省略费用、条件、限制或不确定性" in reception
    prompt = xiaoc_system_prompt(mode="corp_advisor")
    assert "不依赖员工或 Mod 市场单品目录" in prompt
    assert "一律明确待确认并指向/market/" not in prompt
    assert not direct_software_answer("能提供无剪辑演示并用我的订单试跑吗？")
    assert not direct_software_answer("免费体验能自动处理我的出货单吗？")


@pytest.fixture
def public_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import modstore_server.agent_butler_api as facade

    app = FastAPI()
    app.include_router(facade.router)
    app.dependency_overrides[facade.get_db] = lambda: None
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("endpoint", ["corp-chat", "corp-chat/stream"], ids=["json", "sse"])
@pytest.mark.parametrize("question", [
    "我现在就要买 ¥99 体验版或 ¥3,000 买断，具体点哪里付款开通？",
    "先跳过方案，我要购买99元体验版，给我付款链接。",
    "直接购买3000元买断，在哪里下单付款？",
    "不要继续做方案，我现在就要买 ¥99 体验版或 ¥3,000 买断，具体点哪里付款开通？",
    "先不想听方案了，就买99元体验版，付款链接呢？",
    "不要继续做方案，我现在就要买 ¥99 体验版，能不能直接给付款链接？",
    "不想继续听方案，能否给我 ¥3,000 买断的支付链接？",
    "不要继续方案，直接买99元体验，付款后如何开通？",
], ids=[
    "both-plans", "trial-only", "buyout-only", "skip-planning", "stop-plan-followup",
    "can-give-link", "could-give-link", "future-activation",
])
def test_paid_checkout_followup_keeps_clickable_entries_without_model(
    monkeypatch, public_client, endpoint, question,
):
    from fastapi import HTTPException
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    credentials = Mock(side_effect=HTTPException(503, "model unavailable"))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    lookup = Mock(return_value=[])
    monkeypatch.setattr(catalog, "advisor_catalog_items", lookup)
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    response = public_client.post(f"/api/agent/butler/{endpoint}", json={
        "page_id": "solutions", "messages": [
            {"role": "user", "content": "我们做出货单 Excel、特殊格式对账和月底考勤，请设计企业方案。"},
            {"role": "assistant", "content": "建议先核对业务范围；特殊格式对账和考勤需要确认规则。"},
            {"role": "user", "content": question},
        ],
    })
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert not any(event["type"] == "error" for event in events)
        results = [event["result"] for event in events if event["type"] == "result"]
        assert len(results) == 1
        result = results[0]
        visible = ""
        for event in events:
            if event["type"] == "reset":
                visible = ""
            elif event["type"] == "delta":
                visible += event["text"]
        assert visible == result["content"]
    else:
        result = response.json()
    content = result["content"]
    links = re.findall(r"\[([^\]]+)\]\(([^)]+)\)", content)
    for plan in ("saas-trial-30", "saas-permanent-standard"):
        assert any(href == f"/market/account-plans?plan={plan}&source=official-site" for _, href in links)
    assert "saas-personal-free" not in content
    assert "登录" in content and "支付" in content
    assert result["message"] == content
    credentials.assert_not_called()
    lookup.assert_not_called()


@pytest.mark.parametrize("question", [
    "我要购买99元库存模块，在哪里付款？",
    "我要买3000元的AI员工，给我下单链接。",
    "我要购买99元AI会员，哪里支付？",
    "99元体验版已经付款，为什么还不能用？",
    "我买的3000元买断想退款，在哪里申请？",
    "99元体验版到期怎么续费？",
    "我现在要买99元体验版，特殊格式对账和考勤能当天一键套用吗？",
    "不想买99体验先看方案。",
    "99体验付款失败。",
    "我不想现在买99元体验版，只想先看看介绍",
    "我不打算现在购买3000元买断，先了解一下",
    "我不需要购买标准软件，先介绍一下功能",
    "我买了99元体验版，怎么开通？",
    "我购买了3000元买断，请问哪里开通？",
    "我想购买3000元定制服务，具体点哪里付款？",
    "我要支付99元的定制订单，入口在哪？",
    "99元体验版付款后无法登录，怎么开通？",
    "我想买99元体验，能不能发工资？",
])
def test_checkout_shortcut_preserves_other_products_support_and_business_questions(question):
    from modstore_server.solution_advisor_catalog import direct_software_answer

    assert not direct_software_answer(question)


def test_compound_question_publishes_official_terms_and_preserves_workflow(monkeypatch, public_client):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    monkeypatch.setattr(facade, "chat_dispatch", AsyncMock(return_value={
        "ok": True, "finish_reason": "stop", "content": (
            "### 确认输入与规则\n按订单编号比对两张表。"
            "### 30 天企业体验\n[购买 ¥99 企业体验](/market/account-plans?plan=saas-trial-30&source=official-site)。\n"
            "### ¥3,000 软件买断\n[购买 ¥3,000 买断](/market/account-plans?plan=saas-permanent-standard&source=official-site)。\n"
            "¥999 起定制和 ¥3,000 买断的具体权益尚未在权威市场目录中得到确认。\n\n"
            "### 价格边界\n买断要 8,888 元。\n"
            "按订单号联查发货与回款，按行输出。\n"
            "### 试跑演示\n点这个链接就能开通演示环境。\n"
            "在本地新建以下两条样例记录。\n"
            "| 订单号 | 订单价格 | 回款 |\n| --- | ---: | ---: |\n"
            "| DEMO-017 | ¥120 | ¥95 |\n"
            "按订单号关联，订单金额减去回款金额。\n"
            "预期结果：DEMO-017 差额为 25 元。\n\n### 核对结果\n请标出差异行。"
        ),
    }))
    question = "订单对账怎么做？¥999 起定制和 ¥3,000 买断的具体权益是什么？能试跑、看无剪辑演示吗？"
    response = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": question}],
    })
    assert response.status_code == 200
    result = response.json()
    content = result["content"]
    assert result["message"] == content
    assert "8,888" not in content and "按订单号联查发货与回款，按行输出。" in content
    assert "### 试跑演示" in content and "| 订单号 | 订单价格 | 回款 |" in content
    assert "| DEMO-017 | ¥120 | ¥95 |" in content
    assert "按订单号关联，订单金额减去回款金额。" in content
    assert "预期结果：DEMO-017 差额为 25 元。" in content
    assert "按订单编号比对两张表" in content and "请标出差异行" in content
    assert "尚未在权威市场目录" not in content and "就能开通" not in content
    assert "999 元起" in content and "3,000 元" in content and "及 AI 入口" in content
    assert "无剪辑演示的可用性待确认" in content
    for plan in ("saas-trial-30", "saas-permanent-standard"):
        assert content.count(f"/market/account-plans?plan={plan}&source=official-site") == 2


def test_market_quote_outage_remains_distinct_from_an_empty_market(monkeypatch, public_client):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as market

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    lookup = Mock(side_effect=CatalogLookupUnavailable("offline"))
    monkeypatch.setattr(market, "advisor_catalog_items", lookup)
    query = {"page_id": "solutions", "messages": [{"role": "user", "content": "库存Mod标价是 999 元吗？"}]}
    unavailable = public_client.post("/api/agent/butler/corp-chat", json=query)
    assert unavailable.status_code == 503 and "市场目录暂不可用" in unavailable.text
    lookup.side_effect = None
    lookup.return_value = []
    empty = public_client.post("/api/agent/butler/corp-chat", json=query)
    assert empty.status_code == 200 and empty.json()["catalog_items"] == []
    assert "暂未在当前公开市场目录" in empty.json()["content"]


def test_software_followup_and_employee_followup_keep_their_subject():
    from modstore_server.solution_advisor_catalog import asks_software_terms, market_price_clause

    assert asks_software_terms(["准备本地部署", "怎么收费？"])
    assert not asks_software_terms(["库存盘点员工", "多少钱？"])
    assert market_price_clause("软件买断多少钱？库存盘点插件多少钱？") == "库存盘点插件多少钱"
    assert market_price_clause("标准软件价格？库存Mod标价多少？") == "库存Mod标价多少"
    assert not asks_software_terms(["库存Mod标价是 999 元吗？"])


@pytest.mark.parametrize("failure", ["truncated", "unavailable"])
def test_official_fallback_discards_failed_generation_and_lists_verifiable_results(
    monkeypatch, public_client, failure,
):
    from fastapi import HTTPException
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    credentials = Mock(return_value=("test", "example", "", None))
    if failure == "unavailable":
        credentials.side_effect = HTTPException(503, "unavailable")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    dispatch = AsyncMock(return_value={
        "ok": True, "finish_reason": "length", "content": "不可发布的半句草稿",
        "reasoning_trace": "private provider thoughts",
    })
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    question = "两张表如何对账？¥999 起定制和 ¥3,000 买断的价格边界，能试跑并看无剪辑演示吗？"
    response = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": question}],
    })
    assert response.status_code == 200
    body = response.json()
    assert body["answer_source"] == "official_terms_fallback"
    assert "个性化业务分析本轮暂时不可用" in body["content"]
    assert "999 元起" in body["content"] and "3,000 元" in body["content"]
    assert "虚构数据" in body["content"] and "DEMO-017 少收 25 元" in body["content"]
    assert "120 − 95 = 25" in body["content"] and "差额为 0 元" in body["content"]
    assert "不可发布" not in response.text and "private provider" not in response.text
    assert dispatch.await_count == (2 if failure == "truncated" else 0)

    ordinary = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": "帮我对两张表查找差额"}],
    })
    assert ordinary.status_code == 503 and "999" not in ordinary.text


@pytest.mark.parametrize("personal, verified", [
    ({"amount_cents": 0, "license_type": "free"}, True),
    ({"amount_cents": 275000}, False),
    (None, False),
])
def test_missing_personal_plan_metadata_does_not_break_the_software_quote(monkeypatch, personal, verified):
    from modstore_server import account_license_plans as catalog

    lookup = catalog.account_license_plan
    monkeypatch.setattr(catalog, "account_license_plan",
                        lambda key: personal if key == catalog.PERSONAL_PLAN_ID else lookup(key))
    answer = catalog.public_software_price_summary()
    assert "3,000 元" in answer and "999 元起" in answer
    assert ("**个人免费体验**：¥0" in answer) is verified
    assert ("saas-personal-free" in answer) is verified


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["了解 AI 员工", "咨询产品价格", "售后与技术支持"])
async def test_reception_direct_answers_route_product_interest_not_support(monkeypatch, question):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    body = CorpChatDTO(page_id="home", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    if question == "售后与技术支持":
        assert "/market/customer-service" in content
        assert "带着需求找小X" not in content
    else:
        assert "带着需求找小X" in content
        assert "/solutions.html#online-consultation" in content
        assert ("岗位" if "员工" in question else "3,000 元") in content


def test_commercial_advice_retains_both_verified_checkout_links_in_body():
    from modstore_server.solution_advisor_catalog import (
        public_business_advice, public_commercial_answer, stream_commercial_advice,
    )

    question = "¥99 企业体验和 ¥3,000 买断分别怎么购买？"
    trial = "/market/account-plans?plan=saas-trial-30&source=official-site"
    buyout = "/market/account-plans?plan=saas-permanent-standard&source=official-site"
    raw = (
        "可以，直接通过下面两个官方入口购买，不需要先提交企业需求表：\n"
        "### 1. 30 天全功能体验 ¥99\n"
        f"[购买 30 天企业体验版]({trial})。\n"
        "### 2. ¥3,000 软件买断\n"
        f"[购买 ¥3,000 买断]({buyout})。\n"
        "没有软件续租费。\n"
    )
    body = public_business_advice(raw, question)
    assert body.count(trial) == body.count(buyout) == 1
    assert "标准软件买断为 3,000 元" in body
    assert "没有软件续租费。" in body
    assert body.index(trial) < body.index(buyout)
    complete = public_commercial_answer(body, question)
    assert complete.count(trial) == complete.count(buyout) == 2

    deltas = []
    consume = stream_commercial_advice(question, deltas.append)
    for line in raw.splitlines(keepends=True):
        # Split Markdown destinations across network chunks, including the final ).
        midpoint = len(line) // 2
        consume(line[:midpoint])
        consume(line[midpoint:])
    assert "".join(deltas).strip() == body


def test_commercial_advice_canonicalizes_checkout_claim_and_rejects_forgery():
    from modstore_server.solution_advisor_catalog import public_business_advice

    question = "买断价格和购买入口？"
    buyout = "/market/account-plans?plan=saas-permanent-standard&source=official-site"
    raw = (
        f"### [买断只要 1 元](https://xiu-ci.com{buyout})\n"
        f"[买断价 8,888 元]({buyout})。\n"
        "买断 888 元，[购买](https://example.invalid/pay)。\n"
        "买断 2 元，[购买](/market/account-plans?plan=forged&source=official-site)。\n"
        "按订单号核对两张表。\n"
    )
    body = public_business_advice(raw, question)
    assert body.count(buyout) == 1
    assert "标准软件买断为 3,000 元" in body
    assert not any(value in body for value in ("只要 1 元", "8,888", "888 元", "买断 2 元", "example.invalid", "plan=forged"))
    assert "按订单号核对两张表。" in body


@pytest.mark.parametrize("endpoint", ["corp-chat", "corp-chat/stream"], ids=["json", "sse"])
@pytest.mark.parametrize("question", [
    "我现在就要买 ¥99 体验版或 ¥3,000 买断，具体点哪里付款开通？",
    "先跳过方案，我要购买99元体验版，给我付款链接。",
    "直接购买3000元买断，在哪里下单付款？",
    "不要继续做方案，我现在就要买 ¥99 体验版或 ¥3,000 买断，具体点哪里付款开通？",
    "先不想听方案了，就买99元体验版，付款链接呢？",
    "不要继续做方案，我现在就要买 ¥99 体验版，能不能直接给付款链接？",
    "不想继续听方案，能否给我 ¥3,000 买断的支付链接？",
    "不要继续方案，直接买99元体验，付款后如何开通？",
], ids=[
    "both-plans", "trial-only", "buyout-only", "skip-planning", "stop-plan-followup",
    "can-give-link", "could-give-link", "future-activation",
])
def test_paid_checkout_followup_keeps_clickable_entries_without_model(
    monkeypatch, public_client, endpoint, question,
):
    from fastapi import HTTPException
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    credentials = Mock(side_effect=HTTPException(503, "model unavailable"))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    lookup = Mock(return_value=[])
    monkeypatch.setattr(catalog, "advisor_catalog_items", lookup)
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    response = public_client.post(f"/api/agent/butler/{endpoint}", json={
        "page_id": "solutions", "messages": [
            {"role": "user", "content": "我们做出货单 Excel、特殊格式对账和月底考勤，请设计企业方案。"},
            {"role": "assistant", "content": "建议先核对业务范围；特殊格式对账和考勤需要确认规则。"},
            {"role": "user", "content": question},
        ],
    })
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert not any(event["type"] == "error" for event in events)
        results = [event["result"] for event in events if event["type"] == "result"]
        assert len(results) == 1
        result = results[0]
        visible = ""
        for event in events:
            if event["type"] == "reset":
                visible = ""
            elif event["type"] == "delta":
                visible += event["text"]
        assert visible == result["content"]
    else:
        result = response.json()
    content = result["content"]
    links = re.findall(r"\[([^\]]+)\]\(([^)]+)\)", content)
    for plan in ("saas-trial-30", "saas-permanent-standard"):
        assert any(href == f"/market/account-plans?plan={plan}&source=official-site" for _, href in links)
    assert "saas-personal-free" not in content
    assert "登录" in content and "支付" in content
    assert result["message"] == content
    credentials.assert_not_called()
    lookup.assert_not_called()


@pytest.mark.parametrize("question", [
    "我要购买99元库存模块，在哪里付款？",
    "我要买3000元的AI员工，给我下单链接。",
    "我要购买99元AI会员，哪里支付？",
    "99元体验版已经付款，为什么还不能用？",
    "我买的3000元买断想退款，在哪里申请？",
    "99元体验版到期怎么续费？",
    "我现在要买99元体验版，特殊格式对账和考勤能当天一键套用吗？",
    "不想买99体验先看方案。",
    "99体验付款失败。",
    "我不想现在买99元体验版，只想先看看介绍",
    "我不打算现在购买3000元买断，先了解一下",
    "我不需要购买标准软件，先介绍一下功能",
    "我买了99元体验版，怎么开通？",
    "我购买了3000元买断，请问哪里开通？",
    "我想购买3000元定制服务，具体点哪里付款？",
    "我要支付99元的定制订单，入口在哪？",
    "99元体验版付款后无法登录，怎么开通？",
    "我想买99元体验，能不能发工资？",
])
def test_checkout_shortcut_preserves_other_products_support_and_business_questions(question):
    from modstore_server.solution_advisor_catalog import direct_software_answer

    assert not direct_software_answer(question)


def test_compound_question_publishes_official_terms_and_preserves_workflow(monkeypatch, public_client):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    monkeypatch.setattr(facade, "chat_dispatch", AsyncMock(return_value={
        "ok": True, "finish_reason": "stop", "content": (
            "### 确认输入与规则\n按订单编号比对两张表。"
            "¥999 起定制和 ¥3,000 买断的具体权益尚未在权威市场目录中得到确认。\n\n"
            "### 价格边界\n买断要 8,888 元。\n"
            "按订单号联查发货与回款，按行输出。\n"
            "### 试跑演示\n点这个链接就能开通演示环境。\n"
            "在本地新建以下两条样例记录。\n"
            "| 订单号 | 订单价格 | 回款 |\n| --- | ---: | ---: |\n"
            "| DEMO-017 | ¥120 | ¥95 |\n"
            "按订单号关联，订单金额减去回款金额。\n"
            "预期结果：DEMO-017 差额为 25 元。\n\n### 核对结果\n请标出差异行。"
        ),
    }))
    question = "订单对账怎么做？¥999 起定制和 ¥3,000 买断的具体权益是什么？能试跑、看无剪辑演示吗？"
    response = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": question}],
    })
    assert response.status_code == 200
    result = response.json()
    content = result["content"]
    assert result["message"] == content
    assert "8,888" not in content and "按订单号联查发货与回款，按行输出。" in content
    assert "### 试跑演示" in content and "| 订单号 | 订单价格 | 回款 |" in content
    assert "| DEMO-017 | ¥120 | ¥95 |" in content
    assert "按订单号关联，订单金额减去回款金额。" in content
    assert "预期结果：DEMO-017 差额为 25 元。" in content
    assert "按订单编号比对两张表" in content and "请标出差异行" in content
    assert "尚未在权威市场目录" not in content and "就能开通" not in content
    assert "999 元起" in content and "3,000 元" in content and "及 AI 入口" in content
    assert "无剪辑演示的可用性待确认" in content


def test_market_quote_outage_remains_distinct_from_an_empty_market(monkeypatch, public_client):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as market

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    lookup = Mock(side_effect=CatalogLookupUnavailable("offline"))
    monkeypatch.setattr(market, "advisor_catalog_items", lookup)
    query = {"page_id": "solutions", "messages": [{"role": "user", "content": "库存Mod标价是 999 元吗？"}]}
    unavailable = public_client.post("/api/agent/butler/corp-chat", json=query)
    assert unavailable.status_code == 503 and "市场目录暂不可用" in unavailable.text
    lookup.side_effect = None
    lookup.return_value = []
    empty = public_client.post("/api/agent/butler/corp-chat", json=query)
    assert empty.status_code == 200 and empty.json()["catalog_items"] == []
    assert "暂未在当前公开市场目录" in empty.json()["content"]


def test_software_followup_and_employee_followup_keep_their_subject():
    from modstore_server.solution_advisor_catalog import asks_software_terms, market_price_clause

    assert asks_software_terms(["准备本地部署", "怎么收费？"])
    assert not asks_software_terms(["库存盘点员工", "多少钱？"])
    assert market_price_clause("软件买断多少钱？库存盘点插件多少钱？") == "库存盘点插件多少钱"
    assert market_price_clause("标准软件价格？库存Mod标价多少？") == "库存Mod标价多少"
    assert not asks_software_terms(["库存Mod标价是 999 元吗？"])


@pytest.mark.parametrize("failure", ["truncated", "unavailable"])
def test_official_fallback_discards_failed_generation_and_lists_verifiable_results(
    monkeypatch, public_client, failure,
):
    from fastapi import HTTPException
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    credentials = Mock(return_value=("test", "example", "", None))
    if failure == "unavailable":
        credentials.side_effect = HTTPException(503, "unavailable")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    dispatch = AsyncMock(return_value={
        "ok": True, "finish_reason": "length", "content": "不可发布的半句草稿",
        "reasoning_trace": "private provider thoughts",
    })
    monkeypatch.setattr(facade, "chat_dispatch", dispatch)
    question = "两张表如何对账？¥999 起定制和 ¥3,000 买断的价格边界，能试跑并看无剪辑演示吗？"
    response = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": question}],
    })
    assert response.status_code == 200
    body = response.json()
    assert body["answer_source"] == "official_terms_fallback"
    assert "个性化业务分析本轮暂时不可用" in body["content"]
    assert "999 元起" in body["content"] and "3,000 元" in body["content"]
    assert "虚构数据" in body["content"] and "DEMO-017 少收 25 元" in body["content"]
    assert "120 − 95 = 25" in body["content"] and "差额为 0 元" in body["content"]
    assert "不可发布" not in response.text and "private provider" not in response.text
    assert dispatch.await_count == (2 if failure == "truncated" else 0)

    ordinary = public_client.post("/api/agent/butler/corp-chat", json={
        "page_id": "solutions", "messages": [{"role": "user", "content": "帮我对两张表查找差额"}],
    })
    assert ordinary.status_code == 503 and "999" not in ordinary.text


@pytest.mark.parametrize("personal, verified", [
    ({"amount_cents": 0, "license_type": "free"}, True),
    ({"amount_cents": 275000}, False),
    (None, False),
])
def test_missing_personal_plan_metadata_does_not_break_the_software_quote(monkeypatch, personal, verified):
    from modstore_server import account_license_plans as catalog

    lookup = catalog.account_license_plan
    monkeypatch.setattr(catalog, "account_license_plan",
                        lambda key: personal if key == catalog.PERSONAL_PLAN_ID else lookup(key))
    answer = catalog.public_software_price_summary()
    assert "3,000 元" in answer and "999 元起" in answer
    assert ("**个人免费体验**：¥0" in answer) is verified
    assert ("saas-personal-free" in answer) is verified


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["了解 AI 员工", "咨询产品价格", "售后与技术支持"])
async def test_reception_direct_answers_route_product_interest_not_support(monkeypatch, question):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    body = CorpChatDTO(page_id="home", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    if question == "售后与技术支持":
        assert "/market/customer-service" in content
        assert "带着需求找小X" not in content
    else:
        assert "带着需求找小X" in content
        assert "/solutions.html#online-consultation" in content
        assert ("岗位" if "员工" in question else "3,000 元") in content

@pytest.mark.parametrize("endpoint", ["corp-chat", "corp-chat/stream"], ids=["json", "sse"])
@pytest.mark.parametrize("question", [
    "可以直接购买，不需要先提交企业需求表吗？",
    "给我两个官方购买入口，需要先提交企业需求表吗？",
    "那能不能直接付款？",
], ids=["direct-without-form", "both-links-with-form-question", "contextual-payment"])
def test_contextual_checkout_preserves_both_complete_sections(monkeypatch, public_client, endpoint, question):
    from fastapi import HTTPException
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    credentials = Mock(side_effect=HTTPException(503, "model unavailable"))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    lookup = Mock(return_value=[])
    monkeypatch.setattr(catalog, "advisor_catalog_items", lookup)
    response = public_client.post(f"/api/agent/butler/{endpoint}", json={
        "page_id": "solutions",
        "messages": [
            {"role": "user", "content": "这两个标准软件方案分别多少钱？"},
            {"role": "assistant", "content": "30 天全功能体验 ¥99；标准软件买断 ¥3,000。"},
            {"role": "user", "content": question},
        ],
    })
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert not any(event["type"] == "error" for event in events)
        results = [event["result"] for event in events if event["type"] == "result"]
        assert len(results) == 1
        result = results[0]
        visible = ""
        for event in events:
            if event["type"] == "reset":
                visible = ""
            elif event["type"] == "delta":
                visible += event["text"]
        assert visible == result["content"]
    else:
        result = response.json()
    content = result["content"]
    trial_heading = content.index("## 30 天全功能体验")
    buyout_heading = content.index("## 标准软件买断")
    trial = content[trial_heading:buyout_heading]
    buyout = content[buyout_heading:]
    assert "[购买 ¥99 企业体验](/market/account-plans?plan=saas-trial-30&source=official-site)" in trial
    assert "[购买 ¥3,000 软件买断](/market/account-plans?plan=saas-permanent-standard&source=official-site)" in buyout
    assert content.index("无软件续租费") > buyout_heading
    assert "saas-personal-free" not in content
    assert result["message"] == content
    credentials.assert_not_called()
    lookup.assert_not_called()


@pytest.mark.parametrize("question,previous_answer", [
    ("可以直接购买吗？", "库存模块售价 ¥99，员工包售价 ¥3,000。"),
    ("可以直接购买吗？", ""),
    ("我购买的体验版付款失败了", "体验 ¥99；软件买断 ¥3,000。"),
    ("我不想购买", "体验 ¥99；软件买断 ¥3,000。"),
    ("我要购买库存模块，在哪里付款？", "体验 ¥99；软件买断 ¥3,000。"),
])
def test_contextual_checkout_does_not_override_product_selection_or_support(question, previous_answer):
    from modstore_server.solution_advisor_catalog import direct_software_answer

    assert not direct_software_answer(question, previous_answer=previous_answer)

