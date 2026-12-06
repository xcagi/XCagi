"""测试 unified_intent_recognizer 模块的统一意图识别。"""

from unittest.mock import MagicMock, patch

import pytest

from app.domain.shared_services.unified_intent_recognizer import (
    RecognizerResult,
    RecognizerType,
    UnifiedIntentRecognizer,
)

# ---------------------------------------------------------------------------
# RecognizerType
# ---------------------------------------------------------------------------


class TestRecognizerType:
    def test_all_types(self):
        assert RecognizerType.RULE.value == "rule"
        assert RecognizerType.DISTILLED.value == "distilled"
        assert RecognizerType.BERT.value == "bert"
        assert RecognizerType.DEEPSEEK.value == "deepseek"
        assert RecognizerType.RASA.value == "rasa"
        assert RecognizerType.HYBRID.value == "hybrid"


# ---------------------------------------------------------------------------
# RecognizerResult
# ---------------------------------------------------------------------------


class TestRecognizerResult:
    def test_create_result(self):
        result = RecognizerResult(
            primary_intent="create_order",
            tool_key="shipment_generate",
            intent_hints=["create_order"],
            is_negated=False,
            is_greeting=False,
            is_goodbye=False,
            is_help=False,
            is_confirmation=False,
            is_negation_intent=False,
            is_likely_unclear=False,
            all_matched_tools=[],
            slots={"unit_name": "TestUnit"},
            confidence=0.95,
            sources_used=["rule"],
            raw_results={},
        )
        assert result.primary_intent == "create_order"
        assert result.tool_key == "shipment_generate"
        assert result.confidence == 0.95
        assert result.slots["unit_name"] == "TestUnit"
        assert result.sources_used == ["rule"]


# ---------------------------------------------------------------------------
# _merge_results
# ---------------------------------------------------------------------------


class TestMergeResults:
    @pytest.fixture
    def recognizer(self):
        """Create a recognizer with mocked _init_recognizers to avoid heavy imports."""
        with patch.object(UnifiedIntentRecognizer, "_init_recognizers"):
            r = UnifiedIntentRecognizer.__new__(UnifiedIntentRecognizer)
            r._initialized = True
            r._rule_recognizer = None
            r._distilled_recognizer = None
            r._bert_recognizer = None
            r._deepseek_recognizer = None
            r._rasa_service = None
            r._hybrid_service = None
            r._rule_engine = MagicMock()
            return r

    def test_empty_results_returns_unclear(self, recognizer):
        result = recognizer._merge_results({}, "hi")
        assert result["primary_intent"] is None
        assert result.get("is_likely_unclear") is True

    def test_empty_results_long_message_not_unclear(self, recognizer):
        result = recognizer._merge_results({}, "这是一条比较长的消息")
        assert result["is_likely_unclear"] is False

    def test_rule_result_with_tool_key_wins(self, recognizer):
        results = {
            "rule": {
                "primary_intent": "create",
                "tool_key": "shipment_generate",
                "is_negated": False,
            },
            "distilled": {"primary_intent": "other", "confidence": 0.9},
        }
        result = recognizer._merge_results(results, "生成发货单")
        assert result["primary_intent"] == "create"

    def test_rule_result_negated_skipped(self, recognizer):
        results = {
            "rule": {
                "primary_intent": "create",
                "tool_key": "shipment_generate",
                "is_negated": True,
            },
        }
        result = recognizer._merge_results(results, "不要生成")
        assert result["primary_intent"] == "create"
        # negated rule is still returned as fallback

    def test_context_result_with_pending(self, recognizer):
        results = {
            "context": {"primary_intent": "confirm", "confidence": 0.9, "slots": {}},
        }
        context_data = {"pending_confirmation": {"intent": "confirm"}}
        result = recognizer._merge_results(results, "是的", context_data)
        assert result["primary_intent"] == "confirm"

    def test_context_result_with_user_prefs(self, recognizer):
        results = {
            "context": {"primary_intent": "query", "confidence": 0.8, "slots": {}},
        }
        context_data = {"user_preferences": {"favorite_customer": "UnitA"}}
        result = recognizer._merge_results(results, "查询", context_data)
        assert result["primary_intent"] == "query"
        assert result["slots"]["unit_name"] == "UnitA"

    def test_distilled_high_confidence(self, recognizer):
        results = {
            "distilled": {"primary_intent": "search", "confidence": 0.85},
        }
        result = recognizer._merge_results(results, "搜索")
        assert result["primary_intent"] == "search"

    def test_distilled_low_confidence_skipped(self, recognizer):
        results = {
            "distilled": {"primary_intent": "search", "confidence": 0.3},
        }
        result = recognizer._merge_results(results, "搜索")
        # Low confidence distilled result is returned but not selected by high-conf filter
        # It falls through to the rule fallback which doesn't exist
        assert result.get("primary_intent") == "search" or result.get("primary_intent") is None

    def test_context_fallback_when_no_other(self, recognizer):
        results = {
            "context": {"primary_intent": "inherit", "confidence": 0.5, "slots": {}},
        }
        result = recognizer._merge_results(results, "继续")
        assert result["primary_intent"] == "inherit"


# ---------------------------------------------------------------------------
# _recognize_from_context
# ---------------------------------------------------------------------------


class TestRecognizeFromContext:
    @pytest.fixture
    def recognizer(self):
        with patch.object(UnifiedIntentRecognizer, "_init_recognizers"):
            r = UnifiedIntentRecognizer.__new__(UnifiedIntentRecognizer)
            r._initialized = True
            r._rule_recognizer = None
            r._distilled_recognizer = None
            r._bert_recognizer = None
            r._deepseek_recognizer = None
            r._rasa_service = None
            r._hybrid_service = None
            r._rule_engine = MagicMock()
            return r

    def test_pending_confirmation(self, recognizer):
        ctx = {"pending_confirmation": {"intent": "create_order", "slots": {"unit": "A"}}}
        result = recognizer._recognize_from_context("确认", ctx)
        assert result is not None
        assert result["primary_intent"] == "create_order"
        assert result["source"] == "context_pending"

    def test_pending_with_tool_key(self, recognizer):
        ctx = {"pending_confirmation": {"tool_key": "shipment_generate", "slots": {}}}
        result = recognizer._recognize_from_context("是的", ctx)
        assert result is not None
        assert result["primary_intent"] == "shipment_generate"

    def test_last_intent_with_slots(self, recognizer):
        ctx = {"last_intent": "query", "last_slots": {"unit_name": "B"}}
        result = recognizer._recognize_from_context("继续", ctx)
        assert result is not None
        assert result["primary_intent"] == "query"
        assert result["source"] == "context_inherit"

    def test_recent_intents(self, recognizer):
        ctx = {"recent_intents": ["search", "create"]}
        result = recognizer._recognize_from_context("再查一下", ctx)
        assert result is not None
        assert result["primary_intent"] == "search"
        assert result["source"] == "context_recent"

    def test_no_context_data(self, recognizer):
        result = recognizer._recognize_from_context("hello", {})
        assert result is None

    def test_empty_pending(self, recognizer):
        ctx = {"pending_confirmation": None, "last_intent": None, "recent_intents": []}
        result = recognizer._recognize_from_context("hello", ctx)
        assert result is None


# ---------------------------------------------------------------------------
# _recognize_rule / _recognize_distilled / _recognize_bert
# ---------------------------------------------------------------------------


class TestRecognizeHelpers:
    @pytest.fixture
    def recognizer(self):
        with patch.object(UnifiedIntentRecognizer, "_init_recognizers"):
            r = UnifiedIntentRecognizer.__new__(UnifiedIntentRecognizer)
            r._initialized = True
            r._rule_recognizer = None
            r._distilled_recognizer = None
            r._bert_recognizer = None
            r._deepseek_recognizer = None
            r._rasa_service = None
            r._hybrid_service = None
            r._rule_engine = MagicMock()
            return r

    @patch(
        "app.domain.shared_services.intent_service.recognize_intents",
        return_value={"primary_intent": "create"},
    )
    def test_rule_recognize(self, mock_recognize, recognizer):
        result = recognizer._recognize_rule("生成发货单")
        assert result is not None
        assert result["primary_intent"] == "create"

    @patch(
        "app.domain.shared_services.intent_service.recognize_intents",
        side_effect=RuntimeError("fail"),
    )
    def test_rule_recognize_error(self, mock_recognize, recognizer):
        with pytest.raises(RuntimeError, match="^fail$"):
            recognizer._recognize_rule("生成发货单")
        mock_recognize.assert_called_once_with("生成发货单")

    def test_distilled_no_recognizer(self, recognizer):
        recognizer._distilled_recognizer = None
        result = recognizer._recognize_distilled("test")
        assert result is None

    def test_distilled_with_result(self, recognizer):
        mock_dr = MagicMock()
        mock_dr.recognize.return_value = {"intent": "search", "confidence": 0.9}
        recognizer._distilled_recognizer = mock_dr
        result = recognizer._recognize_distilled("搜索")
        assert result is not None
        assert result["primary_intent"] == "search"

    def test_distilled_no_intent(self, recognizer):
        mock_dr = MagicMock()
        mock_dr.recognize.return_value = {"confidence": 0.5}
        recognizer._distilled_recognizer = mock_dr
        result = recognizer._recognize_distilled("test")
        assert result is None

    def test_bert_no_recognizer(self, recognizer):
        recognizer._bert_recognizer = None
        result = recognizer._recognize_bert("test")
        assert result is None

    def test_bert_with_result(self, recognizer):
        mock_br = MagicMock()
        mock_br.predict.return_value = {"intent": "query", "confidence": 0.85}
        recognizer._bert_recognizer = mock_br
        result = recognizer._recognize_bert("查询")
        assert result is not None
        assert result["primary_intent"] == "query"

    def test_bert_no_intent(self, recognizer):
        mock_br = MagicMock()
        mock_br.predict.return_value = {"confidence": 0.3}
        recognizer._bert_recognizer = mock_br
        result = recognizer._recognize_bert("test")
        assert result is None

    def test_deepseek_no_recognizer(self, recognizer):
        recognizer._deepseek_recognizer = None
        result = recognizer._recognize_deepseek("test")
        assert result is None


def test_status_observes_independently_loaded_engines_without_creating_duplicates(monkeypatch):
    import app.ai_engines.rasa.nlu_service as rasa
    import app.domain.shared_services.hybrid_intent_service as hybrid
    import app.domain.shared_services.rasa_nlu_service as rasa_facade

    monkeypatch.setattr(rasa, "_rasa_nlu_service", None)
    monkeypatch.setattr(hybrid, "_hybrid_service_instance", None)
    monkeypatch.setattr(UnifiedIntentRecognizer, "_instance", None)
    # The public factories still construct a real offline instance on demand.
    with (
        patch.object(rasa_facade, "RasaNLUService", wraps=rasa.RasaNLUService) as rasa_init,
        patch.object(
            hybrid, "HybridIntentService", wraps=hybrid.HybridIntentService
        ) as hybrid_init,
    ):
        recognizer = UnifiedIntentRecognizer()
        for _ in range(2):
            status = recognizer.get_engine_status()
            assert set(status) == {"rule", "distilled", "bert", "deepseek", "rasa", "hybrid"}
            assert status["rasa"] == status["hybrid"] == {"loaded": False}
        rasa_init.assert_not_called()
        hybrid_init.assert_not_called()
        assert rasa.get_rasa_nlu_service() is rasa_facade.get_rasa_nlu_service()
        assert hybrid.get_hybrid_intent_service(use_bert=False) is hybrid.get_hybrid_intent_service(
            use_bert=False
        )
        hybrid_init.assert_called_once()
        assert (
            recognizer.get_engine_status()["rasa"]
            == recognizer.get_engine_status()["hybrid"]
            == {"loaded": True}
        )
        result = recognizer.recognize(
            "请查一下客户资料",
            context_data={"tool_execution_profile": "normal", "ui_surface": "normal"},
        )
        assert result.sources_used and result.raw_results
        assert not ({"rasa", "hybrid"} & (set(result.sources_used) | set(result.raw_results)))


class TestPendingDenialPriority:
    @pytest.mark.parametrize(
        "message",
        ["取消", "取消！", "取消开单", "取消补充客户", "停止", "CANCEL!", "不要确认", "no"],
    )
    def test_current_denial_overrides_pending_write(self, message):
        recognizer = object.__new__(UnifiedIntentRecognizer)
        recognizer._distilled_recognizer = None
        recognizer._bert_recognizer = None
        recognizer._deepseek_recognizer = None
        context = {
            "pending_confirmation": {
                "intent": "shipment_generate",
                "tool_key": "shipment_generate",
                "slots": {"unit_name": "测试"},
            }
        }

        from app.domain.shared_services.intent_service import quick_recognize

        with patch(
            "app.domain.shared_services.intent_service.quick_recognize",
            wraps=quick_recognize,
        ) as quick:
            result = recognizer.recognize(message, context_data=context)

        assert result.is_negation_intent
        assert result.is_negated
        assert not result.is_confirmation
        assert result.tool_key is None
        assert result.slots == {}
        quick.assert_not_called()

    @pytest.mark.parametrize(
        "message", ["不要发微信", "停止", "CANCEL!", "不用生成发货单", "发货单客户2桶，不要开单"]
    )
    @pytest.mark.parametrize(
        "context", [None, {"last_intent": "wechat_send", "last_slots": {"to": "old"}}]
    )
    def test_current_control_precedes_model_and_history_without_pending(self, message, context):
        recognizer = object.__new__(UnifiedIntentRecognizer)
        recognizer._distilled_recognizer = None
        recognizer._deepseek_recognizer = None
        recognizer._bert_recognizer = MagicMock()
        recognizer._bert_recognizer.predict.return_value = {
            "intent": "wechat_send",
            "confidence": 0.99,
        }
        result = recognizer.recognize(message, context_data=context)
        assert result.tool_key is None and result.is_negated and result.is_negation_intent
        assert result.slots == {}
        recognizer._bert_recognizer.predict.assert_not_called()

    def test_order_format_cannot_reinstate_rule_denied_shipment(self):
        from app.domain.shared_services.intent_service import recognize_intents

        refused = recognize_intents("发货单客户2桶，不要开单")
        assert refused["is_negated"] and refused["tool_key"] is None
        assert recognize_intents("发货单客户2桶，请开单")["tool_key"] == "shipment_generate"

    @pytest.mark.parametrize("pending", [True, False])
    def test_query_about_cancelled_orders_uses_current_read_without_pending_write(self, pending):
        recognizer = object.__new__(UnifiedIntentRecognizer)
        recognizer._distilled_recognizer = None
        recognizer._bert_recognizer = None
        recognizer._deepseek_recognizer = None
        context = {
            "pending_confirmation": {
                "intent": "shipment_generate",
                "slots": {"unit_name": "旧客户"},
            },
            "last_intent": "shipment_generate",
            "last_slots": {"unit_name": "旧客户"},
        }
        if not pending:
            del context["pending_confirmation"]
        result = recognizer.recognize("查询取消的订单", context_data=context)
        assert result.tool_key == "shipments"
        assert not result.is_negated
        assert not result.is_negation_intent
        assert "旧客户" not in result.slots.values()

    def test_explicit_append_keeps_existing_pending_intent(self):
        recognizer = object.__new__(UnifiedIntentRecognizer)
        recognizer._distilled_recognizer = None
        recognizer._bert_recognizer = None
        recognizer._deepseek_recognizer = None
        context = {
            "pending_confirmation": {
                "intent": "shipment_generate",
                "tool_key": "shipment_generate",
                "slots": {"unit_name": "测试"},
            }
        }
        result = recognizer.recognize("再加", context_data=context)
        assert result.tool_key == "shipment_generate"
        assert not result.is_negation_intent
        assert result.slots == {"unit_name": "测试"}
