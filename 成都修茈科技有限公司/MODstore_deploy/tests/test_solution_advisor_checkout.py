"""Complete official checkout sections in direct and mixed public consultation."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modstore_server.agent_butler_api import ButlerMessageDTO, CorpChatDTO, butler_corp_chat
from tests.test_solution_advisor_catalog import public_client as public_client


def test_filtered_checkout_copy_keeps_both_authoritative_paid_entries():
    from modstore_server.solution_advisor_catalog import (
        public_business_advice,
        public_commercial_answer,
        stream_commercial_advice,
    )

    question = "¥99 体验版或 ¥3,000 买断在哪里购买？特殊格式对账能当天用吗？"
    raw = (
        "可以，直接通过下面两个官方入口购买，不需要先提交企业需求表：\n"
        "### 30 天全功能体验，¥99\n"
        "[购买 30 天企业体验版](/market/account-plans?plan=saas-trial-30&source=official-site)\n"
        "### 企业永久买断，¥3,000\n"
        "[购买企业永久买断](/market/account-plans?plan=saas-permanent-standard&source=official-site)\n"
        "没有软件续租费\n"
        "### 对账规则\n"
        "请先核对订单编号和回款数据。\n"
        "| 订单金额 | ¥99 |\n"
    )
    advice = public_business_advice(raw, question)
    answer = public_commercial_answer(advice, question)
    assert "下面两个官方入口" not in advice
    assert "## 30 天全功能体验" in advice
    assert "## 标准软件买断" in advice
    assert "没有软件续租费" not in advice
    assert "### 对账规则" in advice
    assert "| 订单金额 | ¥99 |" in advice
    trial = "/market/account-plans?plan=saas-trial-30&source=official-site"
    buyout = "/market/account-plans?plan=saas-permanent-standard&source=official-site"
    assert advice.count(trial) == advice.count(buyout) == 1
    assert answer.count(trial) == answer.count(buyout) == 2
    assert "30 天全功能体验 99 元" in advice
    assert "XCAGI 标准软件买断为 3,000 元" in advice
    assert advice.index(trial) < advice.index(buyout)
    shown = [public_commercial_answer("", question)]
    accept = stream_commercial_advice(question, shown.append)
    for line in raw.splitlines(keepends=True):
        accept(line)
    assert "".join(shown) == answer


@pytest.mark.parametrize("endpoint", ["corp-chat", "corp-chat/stream"], ids=["json", "sse"])
@pytest.mark.parametrize(
    "question",
    [
        "可以直接购买，不需要先提交企业需求表吗？",
        "给我两个官方购买入口，需要先提交企业需求表吗？",
        "那能不能直接付款？",
    ],
    ids=["direct-without-form", "both-links-with-form-question", "contextual-payment"],
)
def test_contextual_checkout_preserves_both_complete_sections(
    monkeypatch, public_client, endpoint, question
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
    response = public_client.post(
        f"/api/agent/butler/{endpoint}",
        json={
            "page_id": "solutions",
            "messages": [
                {"role": "user", "content": "这两个标准软件方案分别多少钱？"},
                {"role": "assistant", "content": "30 天全功能体验 ¥99；标准软件买断 ¥3,000。"},
                {"role": "user", "content": question},
            ],
        },
    )
    assert response.status_code == 200
    if endpoint.endswith("/stream"):
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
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
    assert (
        "[购买 ¥99 企业体验](/market/account-plans?plan=saas-trial-30&source=official-site)"
        in trial
    )
    assert (
        "[购买 ¥3,000 软件买断](/market/account-plans?plan=saas-permanent-standard&source=official-site)"
        in buyout
    )
    assert content.index("无软件续租费") > buyout_heading
    assert "saas-personal-free" not in content
    assert result["message"] == content
    credentials.assert_not_called()
    lookup.assert_not_called()


@pytest.mark.parametrize(
    "question,previous_answer",
    [
        ("可以直接购买吗？", "库存模块售价 ¥99，员工包售价 ¥3,000。"),
        ("可以直接购买吗？", ""),
        ("我购买的体验版付款失败了", "体验 ¥99；软件买断 ¥3,000。"),
        ("我不想购买", "体验 ¥99；软件买断 ¥3,000。"),
        ("我要购买库存模块，在哪里付款？", "体验 ¥99；软件买断 ¥3,000。"),
    ],
)
def test_contextual_checkout_does_not_override_product_selection_or_support(
    question, previous_answer
):
    from modstore_server.solution_advisor_catalog import direct_software_answer

    assert not direct_software_answer(question, previous_answer=previous_answer)


def test_commercial_advice_retains_both_verified_checkout_links_in_body():
    from modstore_server.solution_advisor_catalog import (
        public_business_advice,
        public_commercial_answer,
        stream_commercial_advice,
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
    assert "没有软件续租费。" not in body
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
    assert not any(
        value in body
        for value in ("只要 1 元", "8,888", "888 元", "买断 2 元", "example.invalid", "plan=forged")
    )
    assert "按订单号核对两张表。" in body


@pytest.mark.asyncio
@pytest.mark.parametrize("page_id", ["solutions", "home"])
@pytest.mark.parametrize(
    "question",
    [
        "官网首页的播放演示和¥0免费体验在哪里？",
        "免费体验和产品演示入口",
    ],
)
async def test_public_demo_and_free_entry_do_not_require_market_or_model(
    monkeypatch, page_id, question
):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(
        facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM")
    )
    monkeypatch.setattr(
        catalog, "advisor_catalog_items", lambda *_: pytest.fail("unexpected market query")
    )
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
        "3,000 元",
        "999 元起",
        "¥0",
        "99 元",
        "播放演示",
        "saas-personal-free",
        "saas-trial-30",
        "saas-permanent-standard",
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


@pytest.mark.parametrize(
    "question",
    [
        "预算5万元做五金库存",
        "预算5 万元做五金库存",
        "预算3千元做库存",
        "预算3 千元做库存",
        "预算5000美元做五金库存",
        "预算5000 美元做五金库存",
        "库存预算5000 USD",
        "-5000元预算做库存",
        "- 5000 元预算做库存",
        "− 5000 元预算做库存",
        "- ￥5000预算做库存",
        "$5000预算做库存",
        "$ 5000 元预算做库存",
        "USD 5000元预算做库存",
    ],
)
def test_budget_fallback_rejects_unsupported_units_currency_and_signed_amounts(question):
    from modstore_server.solution_advisor_catalog import (
        has_business_budget_context,
        public_terms_fallback,
    )

    assert not has_business_budget_context(question)
    result = public_terms_fallback(question)
    assert "初步配置" not in result["content"]
    assert "预算核算" not in result["content"]
    assert "个性化业务分析本轮暂时不可用" in result["content"]
    assert "manifest_draft" not in result


@pytest.mark.parametrize(
    "question",
    [
        "库存预算5000元。",
        "库存预算 5,000 人民币。",
        "库存预算￥5000，先做库存。",
        "库存，5000预算。",
        "库存，￥ 5000 元的预算。",
        "库存预算5000。",
        "库存预算5000",
    ],
)
def test_budget_fallback_keeps_explicit_yuan_and_delimited_bare_amounts(question):
    from modstore_server.solution_advisor_catalog import (
        has_business_budget_context,
        public_terms_fallback,
    )

    assert has_business_budget_context(question)
    result = public_terms_fallback(question)
    assert "5,000 − 3,000" in result["content"]
    assert "= 2,000 元" in result["content"]
    assert "manifest_draft" not in result


@pytest.mark.parametrize(
    "question",
    [
        "库存预算 3000-5000 元",
        "库存预算5000元—6000元",
        "库存预算5000元–6000元",
        "库存预算5000元－6000元",
        "库存预算5000人民币—6000人民币",
        "库存 3000—5000 元预算",
        "库存预算5000元—6000元，考勤预算5000元",
        "库存预算5000元到约6000元",
        "库存预算5000元到大概6000元",
        "库存预算5000元或6000元",
        "库存预算5000元/6000元",
        "库存5000元到约6000元预算",
        "库存5000元或者大约￥6000元预算",
        "库存5,000人民币 / 6,000人民币预算",
        "库存 -5000 元预算",
        "库存预算5000美元",
        "库存预算5万元",
        "五金批发预算 3000 元，考勤预算 5000 元",
        "只有预算 5000 元",
        "库存 12,34预算",
        "库存 12，34预算",
        "库存 5000.123预算",
        "库存 5000,000预算",
        "库存 1,,234 元预算",
        "库存 1，，234 元预算",
        "库存 1,，234 元预算",
        "库存 1.,234 元预算",
    ],
)
def test_budget_fallback_does_not_guess_ambiguous_or_nonbusiness_amounts(question):
    from modstore_server.solution_advisor_catalog import public_terms_fallback

    result = public_terms_fallback(question)
    assert "初步配置" not in result["content"]
    assert "个性化业务分析本轮暂时不可用" in result["content"]


@pytest.mark.parametrize(
    "question",
    [
        "库存预算5000元，员工10-15人",
        "库存预算5000元，员工10至15人",
        "员工10–15人，库存预算5000元",
        "库存预算5000元，员工10或15人",
        "员工10/15人，库存预算5000元",
        "库存5000元预算",
        "库存 5000 元预算",
        "库存 5000预算",
    ],
)
def test_budget_fallback_recognizes_explicit_amount_without_unrelated_ranges(question):
    from modstore_server.solution_advisor_catalog import public_terms_fallback

    result = public_terms_fallback(question)
    assert "5,000 − 3,000" in result["content"]
    assert "= 2,000 元" in result["content"]
    assert "manifest_draft" not in result
