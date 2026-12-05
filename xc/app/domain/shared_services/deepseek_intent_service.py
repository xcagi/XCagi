"""
DeepSeek 意图识别服务 v2

支持意图组合识别：
- 主意图识别
- 槽位信息提取（单位、数量、规格、联系人等）
- 复合意图理解
"""

import hashlib
import importlib
import logging
import os
import re
from typing import TYPE_CHECKING, Any, cast

from app.domain.context.current_request import current_tenant_id, get_current_request
from app.domain.neuro.cognition.llm_port import get_llm_port
from app.domain.shared_services.intent_slot_helpers import (
    INTENT_DESCRIPTIONS,
    SLOT_DEFINITIONS,
    intent_messages,
)
from app.domain.shared_services.intent_slot_helpers import (
    cn_to_number as cn_to_number,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.performance.cache_manager import get_intent_deepseek_cache

logger = logging.getLogger(__name__)

_QUANTITY_CHARS = frozenset("0123456789一二两三四五六七八九十零")


def _quantity_before_tins(text: str) -> str | None:
    """Return the first contiguous quantity immediately before 桶 in linear time."""
    search_from = 0
    while True:
        bucket = text.find("桶", search_from)
        if bucket < 0:
            return None
        start = bucket
        while start and text[start - 1] in " \t\r\n":
            start -= 1
        end = start
        while start and text[start - 1] in _QUANTITY_CHARS:
            start -= 1
        if start < end:
            return text[start:end]
        search_from = bucket + 1


_intent_recognition_cache = get_intent_deepseek_cache()


def _make_intent_cache_key(message: str) -> str:
    return hashlib.sha256(f"intent_deepseek:v1:{message.strip().lower()}".encode()).hexdigest()


_INTENT_SCHEMA = {
    "type": "object",
    "required": ["intent"],
    "properties": {
        "intent": {"type": "string"},
        "confidence": {"type": "number"},
        "slots": {"type": "object"},
        "reasoning": {"type": "string"},
    },
}

_MAX_INTENT_MESSAGE_CHARS = 4096
_MAX_INTENT_RESPONSE_CHARS = 32_768


class DeepSeekIntentRecognizer:
    _cache_key = staticmethod(_make_intent_cache_key)
    _cache_fallback = True
    _message_limit: int | None = _MAX_INTENT_MESSAGE_CHARS

    def __init__(
        self,
        api_key: str | None = None,
        confidence_threshold: float = 0.5,
        timeout: float = 30.0,
        max_retries: int = 3,
    ):
        self.api_key = api_key
        self.confidence_threshold = confidence_threshold
        self.timeout = timeout
        self.max_retries = max_retries
        self._client = None

    def _get_api_key(self) -> str:
        return self.api_key or get_deepseek_api_key()

    async def recognize(
        self, message: str, context: list[dict[str, str]] | None = None
    ) -> dict[str, Any]:
        """带槽位提取的意图识别（带缓存）"""
        if self._message_limit is not None and len(message) > self._message_limit:
            return self._fallback_result(message)
        port = get_llm_port()
        shared = (
            not context
            and not self.api_key
            and get_current_request() is None
            and current_tenant_id() is None
            and port.allows_shared_cache()
        )
        cache_key = self._cache_key(message) if shared else None
        cached = _intent_recognition_cache.get(cache_key) if cache_key else None
        if cached:
            logger.debug("DeepSeek intent cache hit")
            return cast("dict[str, Any]", cached)

        logger.info("[INTENT_CACHE] 缓存未命中，需要调用 DeepSeek API")

        messages = intent_messages(message, context, INTENT_DESCRIPTIONS, SLOT_DEFINITIONS)
        structured = await port.complete_structured(
            messages,
            schema=_INTENT_SCHEMA,
            timeout_seconds=self.timeout,
            max_repairs=self.max_retries - 1,
            profile="intent",
            temperature=0.1,
            max_tokens=300,
        )
        result = (
            self._fallback_result(message)
            if structured is None
            else self._normalize_intent_payload(structured, message)
        )
        if cache_key and (structured is not None or self._cache_fallback):
            _intent_recognition_cache.set(cache_key, result)
        return result

    def _normalize_intent_payload(
        self, data: dict[str, Any], original_message: str
    ) -> dict[str, Any]:
        """complete_structured 校验通过后的收尾：意图白名单 + 槽位归一化。"""
        intent = str(data.get("intent") or "")
        if intent not in INTENT_DESCRIPTIONS and intent != "negation":
            return self._fallback_result(original_message)
        confidence = float(data.get("confidence") or 0.5)
        raw_slots = data.get("slots")
        slots = raw_slots if isinstance(raw_slots, dict) else {}
        return {
            "intent": intent,
            "confidence": min(confidence, 1.0),
            "slots": self._normalize_slots(slots, original_message),
            "reasoning": str(data.get("reasoning") or ""),
            "source": "deepseek",
        }

    def _parse_response(self, content: str, original_message: str) -> dict[str, Any]:
        import json

        content = content.strip()
        if len(content) > _MAX_INTENT_RESPONSE_CHARS:
            return self._fallback_result(original_message)
        if content.startswith("```"):
            lines = content.split("\n")
            for i, line in enumerate(lines):
                if "{" in line:
                    content = "\n".join(lines[i:])
                    break

        try:
            data = json.loads(content)
            intent = data.get("intent", "")
            confidence = float(data.get("confidence", 0.5))
            slots = data.get("slots", {})
            reasoning = data.get("reasoning", "")

            if intent in INTENT_DESCRIPTIONS or intent == "negation":
                normalized_slots = self._normalize_slots(slots, original_message)
                return {
                    "intent": intent,
                    "confidence": min(confidence, 1.0),
                    "slots": normalized_slots,
                    "reasoning": reasoning,
                    "source": "deepseek",
                }
        except json.JSONDecodeError:
            pass

        try:
            json_match = re.search(r"\{.*\}", content, re.DOTALL)
            if json_match:
                data = json.loads(json_match.group())
                intent = data.get("intent", "")
                confidence = float(data.get("confidence", 0.5))
                slots = data.get("slots", {})
                reasoning = data.get("reasoning", "")

                if intent in INTENT_DESCRIPTIONS or intent == "negation":
                    normalized_slots = self._normalize_slots(slots, original_message)
                    return {
                        "intent": intent,
                        "confidence": min(confidence, 1.0),
                        "slots": normalized_slots,
                        "reasoning": reasoning,
                        "source": "deepseek",
                    }
        except (json.JSONDecodeError, ValueError):
            pass

        return self._fallback_result(original_message, content)

    def _normalize_slots(self, slots: dict, message: str) -> dict[str, Any]:
        """规范化槽位值"""
        normalized: dict[str, Any] = {}

        for key, value in slots.items():
            if not value:
                continue

            value = str(value).strip()

            if key == "quantity_tins":
                quantity = _quantity_before_tins(value) or _quantity_before_tins(message)
                if quantity:
                    normalized[key] = self._cn_to_number(quantity)
                else:
                    digits = re.search(r"\d+", value)
                    normalized[key] = int(digits.group()) if digits else value

            elif key == "tin_spec":
                match = re.search(r"规格\s*(\d+)", message)
                if match:
                    normalized[key] = float(match.group(1))
                else:
                    digits = re.search(r"\d+", value)
                    normalized[key] = float(digits.group()) if digits else value

            elif key == "unit_name":
                give_index = message.find("给")
                unit = ""
                if give_index >= 0:
                    start = give_index + 1
                    while start < len(message) and message[start].isspace():
                        start += 1
                    end = start
                    while end < len(message) and message[end] not in "，,。 \t\r\n":
                        end += 1
                    unit = message[start:end]
                if not unit:
                    suffix_indices = [
                        index for suffix in ("的", "发货单") if (index := message.find(suffix)) > 0
                    ]
                    if suffix_indices:
                        suffix_index = min(suffix_indices)
                        start = suffix_index
                        while start and message[start - 1] not in "，,。 \t\r\n":
                            start -= 1
                        unit = message[start:suffix_index].rstrip()
                if unit:
                    normalized[key] = unit
                else:
                    normalized[key] = value

            elif key in ("contact_person", "contact_phone", "contact_address"):
                normalized[key] = value

            else:
                normalized[key] = value

        return normalized

    _cn_to_number = staticmethod(cn_to_number)

    def _fallback_result(self, message: str, raw_response: str = "") -> dict[str, Any]:
        return {
            "intent": None,
            "confidence": 0.0,
            "slots": {},
            "reasoning": "DeepSeek 识别失败",
            "source": "deepseek",
            "raw_response": raw_response,
        }


_hybrid_module = importlib.import_module("app.domain.shared_services.deepseek_hybrid_intent")
if TYPE_CHECKING:
    from app.domain.shared_services.deepseek_hybrid_intent import HybridIntentWithDeepSeek
else:
    HybridIntentWithDeepSeek = _hybrid_module.HybridIntentWithDeepSeek


_deepseek_recognizer: DeepSeekIntentRecognizer | None = None
_hybrid_with_deepseek: HybridIntentWithDeepSeek | None = None


def get_deepseek_intent_recognizer(
    api_key: str | None = None, confidence_threshold: float = 0.5
) -> DeepSeekIntentRecognizer:
    global _deepseek_recognizer
    if _deepseek_recognizer is None:
        _deepseek_recognizer = DeepSeekIntentRecognizer(
            api_key=api_key, confidence_threshold=confidence_threshold
        )
    return _deepseek_recognizer


def get_hybrid_intent_with_deepseek(
    use_deepseek: bool = True,
    rule_priority: bool = True,
    confidence_threshold: float = 0.6,
    use_distilled: bool = False,
    reset: bool = False,
) -> HybridIntentWithDeepSeek:
    global _hybrid_with_deepseek
    if _hybrid_with_deepseek is None or reset:
        _hybrid_with_deepseek = HybridIntentWithDeepSeek(
            use_deepseek=use_deepseek,
            rule_priority=rule_priority,
            confidence_threshold=confidence_threshold,
            use_distilled=use_distilled,
        )
    return _hybrid_with_deepseek


def reset_deepseek_intent_services():
    global _deepseek_recognizer, _hybrid_with_deepseek
    _deepseek_recognizer = None
    _hybrid_with_deepseek = None


def get_deepseek_api_key() -> str:
    """获取 DeepSeek API Key，优先环境变量，其次配置文件"""
    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if key:
        return key
    try:
        from app.utils.path_io.path_utils import get_resource_path

        config_path = get_resource_path("config", "deepseek_config.py")
        if config_path and os.path.exists(config_path):
            import importlib.util

            spec = importlib.util.spec_from_file_location("xcagi_deepseek_config", config_path)
            if spec and spec.loader:
                config_module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(config_module)
                return getattr(config_module, "DEEPSEEK_API_KEY", "") or ""
    except RECOVERABLE_ERRORS:
        logger.debug("suppressed exception", exc_info=True)
    return ""


# NEURO-DDD: 为 Services 层类添加 instrumentation
from app.neuro_bus.neuro_service_instrumentation import instrument_service_layer_class

instrument_service_layer_class(
    DeepSeekIntentRecognizer, "app.domain.shared_services.deepseek_intent_service"
)
instrument_service_layer_class(
    HybridIntentWithDeepSeek, "app.domain.shared_services.deepseek_intent_service"
)
