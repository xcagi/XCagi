"""Regression coverage for visitor-first website reception."""

import json
from unittest.mock import AsyncMock, Mock

import pytest

from modstore_server import agent_butler_api as butler
from modstore_server import agent_butler_api_merged as implementation

PAIN = "我们十几人小贸易公司，每天手理出货单和考勤表"
ANSWER = (
    "十几人的贸易公司每天还要手工整理出货单和考勤，确实会占用不少时间。"
    "可以先从现有表格提取数据和核对异常开始。出货单目前是 Excel 表，还是从业务系统导出的？"
)


@pytest.fixture
def price_summary(monkeypatch):
    summary = Mock(return_value="CURRENT_OFFICIAL_PRICE_SUMMARY")
    monkeypatch.setattr(implementation, "public_software_price_summary", summary)
    monkeypatch.setattr(
        "modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: ""
    )
    return summary


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "user", "content": PAIN}],
        [
            {"role": "user", "content": "软件多少钱？"},
            {"role": "assistant", "content": "前一轮已经介绍价格。"},
            {"role": "user", "content": PAIN},
        ],
    ],
)
def test_reception_does_not_inject_price_summary_into_unpriced_business_turn(
    price_summary, messages
):
    body = implementation.CorpChatDTO(page_id="home", messages=messages)
    prompt = implementation._build_corp_messages(body)[0]["content"]
    price_summary.assert_not_called()
    assert "CURRENT_OFFICIAL_PRICE_SUMMARY" not in prompt
    assert "先用一句自然、具体的话接住" in prompt
    assert "不主动报价、列收费总表" in prompt


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "user", "content": "我们每天手工整理出货单，XCAGI 多少钱？"}],
        [{"role": "user", "content": "我想购买企业软件，哪里付款？"}],
        [
            {"role": "user", "content": "了解软件买断"},
            {"role": "assistant", "content": "可以介绍软件。"},
            {"role": "user", "content": "怎么收费？"},
        ],
    ],
)
def test_reception_keeps_verified_facts_for_commercial_questions(price_summary, messages):
    body = implementation.CorpChatDTO(page_id="home", messages=messages)
    prompt = implementation._build_corp_messages(body)[0]["content"]
    price_summary.assert_called_once_with()
    assert "CURRENT_OFFICIAL_PRICE_SUMMARY" in prompt
    assert "只按客户本轮实际问题使用" in prompt


def test_solution_planner_retains_catalog_context(price_summary, monkeypatch):
    monkeypatch.setattr(
        "modstore_server.solution_advisor_catalog.advisor_catalog_items",
        lambda *a, **kw: [],
    )
    body = implementation.CorpChatDTO(
        page_id="solutions",
        messages=[{"role": "user", "content": PAIN}],
    )
    prompt = implementation._build_corp_messages(body)[0]["content"]
    price_summary.assert_called_once_with()
    assert "CURRENT_OFFICIAL_PRICE_SUMMARY" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
async def test_opening_business_conversation_has_no_server_price_preface(
    price_summary,
    monkeypatch,
    stream,
):
    from fastapi import Request

    monkeypatch.setattr(butler, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(butler, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(
        butler,
        "_resolve_corp_credentials",
        lambda *_: ("openai", "test", "test-key", None),
    )

    async def upstream(*args, **kwargs):
        assert "CURRENT_OFFICIAL_PRICE_SUMMARY" not in kwargs["messages"][0]["content"]
        yield {"type": "delta", "delta": ANSWER}
        yield {"type": "finish", "finish_reason": "stop"}

    completion = AsyncMock(return_value={"ok": True, "content": ANSWER, "finish_reason": "stop"})
    monkeypatch.setattr(butler, "chat_dispatch", completion)
    monkeypatch.setattr(butler, "chat_dispatch_stream", upstream)
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1)})
    body = implementation.CorpChatDTO(
        page_id="home",
        messages=[{"role": "user", "content": PAIN}],
    )

    if stream:
        response = await implementation.butler_corp_chat_stream(
            request,
            body,
            db=None,
            authorization=None,
        )
        events = [
            json.loads(frame.removeprefix("data: ")) async for frame in response.body_iterator
        ]
        assert not any(event["type"] in ("error", "reset") for event in events)
        assert "".join(event["text"] for event in events if event["type"] == "delta") == ANSWER
        assert events[-1]["type"] == "result"
        result = events[-1]["result"]
        completion.assert_not_awaited()
    else:
        result = await implementation.butler_corp_chat(request, body, db=None, authorization=None)
        assert (
            "CURRENT_OFFICIAL_PRICE_SUMMARY"
            not in completion.await_args.kwargs["messages"][0]["content"]
        )

    price_summary.assert_not_called()
    assert result["content"] == result["message"] == ANSWER
    assert "当前官方收费与服务边界" not in result["content"]
