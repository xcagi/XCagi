"""Public DeepSeek classifier contract over the shared structured intent recognizer."""

from __future__ import annotations

from typing import Any

from app.domain.shared_services.deepseek_intent_service import DeepSeekIntentRecognizer
from app.domain.shared_services.intent_slot_helpers import (
    INTENT_DESCRIPTIONS as INTENT_DESCRIPTIONS,
)
from app.domain.shared_services.intent_slot_helpers import SLOT_DEFINITIONS as SLOT_DEFINITIONS
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.performance.cache_manager import cache_key


class DeepseekIntentClassifier(DeepSeekIntentRecognizer):
    _cache_fallback = False
    _response_limit = None
    _message_limit = None  # This public classifier accepts inputs up to the bound model's budget.

    @staticmethod
    def _cache_key(message: str) -> str:
        return cache_key("deepseek-classifier:v1", message)

    def load_model(self) -> bool:
        return True

    async def recognize(
        self, message: str, context: list[dict[str, str]] | None = None
    ) -> dict[str, Any]:
        # Direct SDK imports can run outside the HTTP/worker bootstrap. Importing
        # the provider registry wires the same structured port without model I/O.
        from app.infrastructure.llm.providers import registry as _registry  # noqa: F401

        if self.max_retries <= 0:
            return self._fallback_result(message)
        try:
            return await super().recognize(message, context)
        except RECOVERABLE_ERRORS as exc:
            # The shared port decides whether a transport can be retried. This
            # public API returns its documented unknown result without redispatch.
            return self._fallback_result(message, type(exc).__name__)

    def _normalize_intent_payload(
        self, data: dict[str, Any], original_message: str
    ) -> dict[str, Any]:
        return {**data, "source": "deepseek"}

    def _fallback_result(self, message: str, raw_response: str = "") -> dict[str, Any]:
        return {
            "intent": "unk",
            "confidence": 0.0,
            "slots": {},
            "reasoning": f"API 调用失败：{raw_response or '未获得可用的意图响应'}",
            "source": "deepseek",
        }

    def predict(self, text: str) -> dict[str, Any]:
        return {"intent": "unk", "confidence": 0.0, "source": "deepseek"}
