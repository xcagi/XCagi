"""deepseek_intent_service 迁移后：坏 JSON 自动修复 + 终败降级。"""

from __future__ import annotations

from importlib import import_module
from unittest.mock import AsyncMock, patch

import pytest

from app.domain.shared_services.deepseek_intent_service import DeepSeekIntentRecognizer


def _payload(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


@pytest.mark.asyncio
class TestStructuredRepair:
    async def test_bad_json_repaired_returns_intent(self):
        recognizer = DeepSeekIntentRecognizer(api_key="k")
        good = '{"intent": "shipment_generate", "confidence": 0.9, "slots": {}, "reasoning": "r"}'
        with patch(
            "app.infrastructure.llm.invoke.chat_completion_openai_format",
            new=AsyncMock(side_effect=[_payload("垃圾输出"), _payload(good)]),
        ) as mock_call:
            result = await recognizer.recognize("REPAIR_UNIQUE_001 开一张发货单")
        assert result["intent"] == "shipment_generate"
        assert result["source"] == "deepseek"
        assert mock_call.await_count == 2
        # 第二次调用带上了修复 prompt
        repair_messages = mock_call.await_args_list[1].args[0]
        assert repair_messages[-1]["role"] == "user"
        assert "未通过 JSON" in repair_messages[-1]["content"]

    async def test_persistent_bad_json_falls_back(self):
        recognizer = DeepSeekIntentRecognizer(api_key="k")
        with patch(
            "app.infrastructure.llm.invoke.chat_completion_openai_format",
            new=AsyncMock(return_value=_payload("永远不是 JSON")),
        ):
            result = await recognizer.recognize("REPAIR_UNIQUE_002 开一张发货单")
        assert result["intent"] is None
        assert result["source"] == "deepseek"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entrypoint",
    [
        "app.mod_sdk.services",
        "app.services",
        "app.neuro_bus.integrations.intent_integration",
    ],
)
async def test_non_http_entrypoints_wire_structured_completion(monkeypatch, entrypoint):
    from app.domain.neuro.cognition import llm_port
    from app.domain.shared_services import unified_intent_recognizer
    from app.infrastructure.llm import invoke

    recognizer = DeepSeekIntentRecognizer(api_key="k")
    monkeypatch.setattr(
        unified_intent_recognizer, "get_unified_intent_recognizer", lambda: recognizer
    )
    complete = AsyncMock(
        return_value=_payload(
            '{"intent": "shipment_generate", "confidence": 0.9, "slots": {}, "reasoning": "r"}'
        )
    )
    monkeypatch.setattr(invoke, "chat_completion_openai_format", complete)
    module = import_module(entrypoint)
    # Exercise explicit composition even when infrastructure modules are already cached.
    monkeypatch.setattr(llm_port, "_source", None)
    if entrypoint.endswith("intent_integration"):
        entry = module.NeuroIntentRecognizer(reflex_arc=object())._base
    else:
        entry = module.get_unified_intent_recognizer()

    result = await entry.recognize(f"COLD_START_{entrypoint} 开一张发货单")

    assert result["intent"] == "shipment_generate"
    assert result["source"] == "deepseek"
    complete.assert_awaited_once()


@pytest.mark.parametrize("engine_api", [False, True], ids=["domain", "engine"])
@pytest.mark.asyncio
async def test_request_scoped_clients_isolate_same_intent_without_caching_secrets(
    monkeypatch, engine_api
):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.ai_engines.deepseek.intent_service import DeepseekIntentClassifier
    from app.domain.context.current_request import tenant_scope
    from app.domain.shared_services import deepseek_intent_service as domain
    from app.infrastructure.llm.client import llm_client_scope
    from app.utils.performance.cache_manager import LRUTTLCache

    cache = LRUTTLCache()
    monkeypatch.setattr(domain, "_intent_recognition_cache", cache)
    subject = DeepseekIntentClassifier() if engine_api else DeepSeekIntentRecognizer()
    calls = []
    with tenant_scope(None):
        for owner, intent in (("first", "products"), ("second", "customers")):
            complete = Mock(return_value=_payload('{"intent":"' + intent + '","slots":{}}'))
            client = SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(create=complete))
            )
            with llm_client_scope(client, f"{owner}-model"):
                result = await subject.recognize("上一步选中的内容")
            assert result["intent"] == intent
            complete.assert_called_once()
            calls.append(complete.call_args.kwargs["model"])
    assert calls == ["first-model", "second-model"] and len(cache) == 0


@pytest.mark.parametrize("engine_api", [False, True], ids=["domain", "engine"])
@pytest.mark.parametrize("reason", ["denial", "unknown", "refusal"])
@pytest.mark.asyncio
async def test_intent_recognizer_does_not_repeat_denied_or_uncertain_requests(engine_api, reason):
    import httpx

    from app.ai_engines.deepseek.intent_service import DeepseekIntentClassifier

    subject = (DeepseekIntentClassifier if engine_api else DeepSeekIntentRecognizer)(max_retries=3)
    exceptions = {
        "denial": httpx.HTTPStatusError(
            "denied",
            request=httpx.Request("POST", "https://example.invalid"),
            response=httpx.Response(403),
        ),
        "unknown": httpx.ReadTimeout("response not received"),
    }
    if reason == "refusal":
        provider = AsyncMock(return_value={"choices": [{"message": {"refusal": "declined"}}]})
    else:
        provider = AsyncMock(side_effect=exceptions[reason])
    with patch("app.infrastructure.llm.invoke.chat_completion_openai_format", provider):
        if engine_api or reason == "refusal":
            result = await subject.recognize("识别一次", [{"role": "user", "content": "原任务"}])
            assert result["intent"] == ("unk" if engine_api else None)
        else:
            with pytest.raises(type(exceptions[reason])):
                await subject.recognize("识别一次", [{"role": "user", "content": "原任务"}])
    provider.assert_awaited_once()


@pytest.mark.parametrize("engine_api", [False, True], ids=["domain", "engine"])
@pytest.mark.asyncio
async def test_recognizer_deadline_cancels_the_original_model_call(engine_api):
    import asyncio

    from app.ai_engines.deepseek.intent_service import DeepseekIntentClassifier

    subject = (DeepseekIntentClassifier if engine_api else DeepSeekIntentRecognizer)(timeout=0.03)
    cancelled = asyncio.Event()

    async def hold(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    with patch(
        "app.infrastructure.llm.invoke.chat_completion_openai_format", AsyncMock(side_effect=hold)
    ) as provider:
        result = await asyncio.wait_for(subject.recognize("检查延时"), timeout=2)
    assert result["intent"] == ("unk" if engine_api else None) and cancelled.is_set()
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_public_classifier_preserves_raw_intent_fields_and_its_model_input_range():
    from app.ai_engines.deepseek.intent_service import DeepseekIntentClassifier

    raw = '{"intent":"pack_custom","confidence":0.81,"slots":{"sku":"A1"},"review":["a","b"]}'
    provider = AsyncMock(return_value=_payload(raw))
    with patch("app.infrastructure.llm.invoke.chat_completion_openai_format", provider):
        result = await DeepseekIntentClassifier().recognize("货" * 4097)
        bounded = await DeepSeekIntentRecognizer().recognize("货" * 4097)
    assert result == {
        "intent": "pack_custom",
        "confidence": 0.81,
        "slots": {"sku": "A1"},
        "review": ["a", "b"],
        "source": "deepseek",
    }
    assert bounded["intent"] is None and provider.await_count == 1


@pytest.mark.parametrize("extra,expected", [(0, "products"), (1, None)])
@pytest.mark.asyncio
async def test_domain_intent_response_bound_precedes_json_parse_and_repair(extra, expected):
    from app.infrastructure.llm import structured_output

    prefix, suffix = '{"intent":"products","unused":"', '"}'
    raw = prefix + "x" * (32768 - len(prefix) - len(suffix) + extra) + suffix
    provider = AsyncMock(return_value=_payload(raw))
    with (
        patch("app.infrastructure.llm.invoke.chat_completion_openai_format", provider),
        patch.object(
            structured_output, "extract_json", wraps=structured_output.extract_json
        ) as parse,
    ):
        result = await DeepSeekIntentRecognizer().recognize("查询产品")
    assert result["intent"] == expected
    assert parse.call_count == (0 if extra else 1)
    provider.assert_awaited_once()


@pytest.mark.parametrize(
    "content,intent,confidence,reasoning",
    [
        (
            '{"intent":"products","confidence":0.9,"slots":{},"reasoning":"库存"}',
            "products",
            0.9,
            "库存",
        ),
        ('{"intent":"greet","confidence":2.5}', "greet", 1.0, ""),
        ('{"intent":"negation"}', "negation", 0.5, ""),
        ('```json\n{"intent":"greet"}\n```', "greet", 0.5, ""),
        ('说明 {"intent":"greet"} 结束', "greet", 0.5, ""),
        ('{"intent":"unregistered"}', None, 0.0, "DeepSeek 识别失败"),
        ('{"intent":"greet","confidence":"bad"}', None, 0.0, "DeepSeek 识别失败"),
        ("```json\nempty\n```", None, 0.0, "DeepSeek 识别失败"),
        ("不是 JSON", None, 0.0, "DeepSeek 识别失败"),
        ("", None, 0.0, "DeepSeek 识别失败"),
    ],
)
@pytest.mark.asyncio
async def test_recognize_uses_one_parser_for_business_results(
    content, intent, confidence, reasoning
):
    provider = AsyncMock(return_value=_payload(content))
    with patch("app.infrastructure.llm.invoke.chat_completion_openai_format", provider):
        result = await DeepSeekIntentRecognizer(max_retries=1).recognize("识别普通业务意图")
    assert result["intent"] == intent and result["confidence"] == confidence
    assert result["source"] == "deepseek" and result["reasoning"] == reasoning
    provider.assert_awaited_once()


@pytest.mark.asyncio
async def test_tenant_scoped_intents_are_not_served_from_the_public_cache(monkeypatch):
    from app.domain.context.current_request import tenant_scope
    from app.domain.shared_services import deepseek_intent_service as domain
    from app.utils.performance.cache_manager import LRUTTLCache

    cache = LRUTTLCache()
    monkeypatch.setattr(domain, "_intent_recognition_cache", cache)
    provider = AsyncMock(
        side_effect=[
            _payload('{"intent":"help"}'),
            _payload('{"intent":"products"}'),
            _payload('{"intent":"customers"}'),
        ]
    )
    recognizer = DeepSeekIntentRecognizer()
    with patch("app.infrastructure.llm.invoke.chat_completion_openai_format", provider):
        for tenant, expectation in (
            (None, "help"),
            (7, "products"),
            (9, "customers"),
            (None, "help"),
        ):
            with tenant_scope(tenant):
                result = await recognizer.recognize("同一查询")
                assert result["intent"] == expectation
    assert len(cache) == 1 and provider.await_count == 3
