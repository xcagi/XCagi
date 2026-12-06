"""Full rule-engine recognition pipeline behind the intent-service facade."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, cast

from app.di.registry import get_service_registry


def recognize_intents_impl(message: str) -> dict[str, Any]:
    """
    全流程意图识别入口

    Returns:
        意图识别结果字典，包含：
        - primary_intent: 主意图 id
        - tool_key: 建议触发的工具 key
        - intent_hints: 用于上下文的 hint 列表
        - is_negated: 是否判定为否定式
        - is_greeting: 是否问候
        - is_goodbye: 是否再见
        - is_help: 是否帮助请求
        - is_likely_unclear: 短句且无任何意图匹配
        - all_matched_tools: 所有匹配到的 (intent_id, tool_key) 列表
    """
    # Lazy import: helpers live in intent_service; avoid import cycle.
    from app.domain.shared_services import intent_service as facade

    _normalize = facade._normalize
    _make_intent_cache_key = facade._make_intent_cache_key
    _intent_cache = facade._intent_cache
    _reflex_basic_intents = facade._reflex_basic_intents
    RECOVERABLE_ERRORS = facade.RECOVERABLE_ERRORS
    logger = facade.logger
    get_rule_engine = facade.get_rule_engine
    is_negation = facade.is_negation
    _negation_action_keywords = facade._negation_action_keywords

    msg = _normalize(message)
    msg_lower = (msg or "").lower()

    # Customer names are resolved from the current tenant's live business data.
    unit_model_match = re.search(r"([^\s的]{2,10})的(\d+[A-Z]?)", msg)
    cache_key = None if unit_model_match else _make_intent_cache_key(message)
    cached_result = _intent_cache.get(cache_key) if cache_key else None
    if cached_result is not None:
        return deepcopy(cast("dict[str, Any]", cached_result))

    result: dict[str, Any] = {
        "primary_intent": None,
        "tool_key": None,
        "intent_hints": [],
        "is_negated": False,
        "is_greeting": False,
        "is_goodbye": False,
        "is_help": False,
        "is_confirmation": False,
        "is_negation_intent": False,
        "is_likely_unclear": False,
        "all_matched_tools": [],
        "intent_source": "rule",
        "confidence": 0.0,
    }

    try:
        from app.domain.conversation.services.chat_tool_intent import looks_like_raw_sql

        if looks_like_raw_sql(msg):
            result["is_likely_unclear"] = False
            result["blocked_reason"] = "raw_sql"
            if cache_key:
                _intent_cache.set(cache_key, deepcopy(result))
            return result
    except RECOVERABLE_ERRORS as exc:
        logger.warning("raw SQL guard skipped: %s", exc)

    try:
        basic_intents = _reflex_basic_intents(message)
    except RECOVERABLE_ERRORS as exc:
        logger.warning("reflex basic intents skipped: %s", exc)
        basic_intents = {
            "is_greeting": False,
            "is_goodbye": False,
            "is_help": False,
            "is_confirmation": False,
            "is_negation_intent": False,
            "is_negated": False,
        }
    result.update(basic_intents)

    engine = get_rule_engine()

    tool_matches = engine.match_intents(msg)
    result["all_matched_tools"] = [(m["id"], m["tool_key"]) for m in tool_matches]

    if tool_matches:
        best = tool_matches[0]
        intent_id = best["id"]
        tool_key = best["tool_key"]
        block_if_negated = best["block_if_negated"]

        result["primary_intent"] = intent_id
        # 置信度纪律：透出命中意图的优先级（新增字段，向后兼容；消费方 .get 取值）
        result["matched_priority"] = best.get("priority", 0)

        negated = is_negation(message, action_keywords=best.get("keywords"))
        result["is_negated"] = negated

        if not (negated and block_if_negated):
            result["tool_key"] = tool_key

        if intent_id == "shipment_generate":
            result["intent_hints"].append("shipment_generate")
        elif intent_id == "shipment_template":
            if "template_query" not in result["intent_hints"]:
                result["intent_hints"].append("template_query")

        if "upload_file" in (m["tool_key"] for m in tool_matches):
            if "upload_file" not in result["intent_hints"]:
                result["intent_hints"].append("upload_file")

    hint_matches = engine.match_hint_intents(msg)
    for h in hint_matches:
        if h not in result["intent_hints"]:
            result["intent_hints"].append(h)

    if ("模板" in msg or "template" in msg_lower) and "template_query" not in result[
        "intent_hints"
    ]:
        result["intent_hints"].append("template_query")

    if ("生成发货单" in msg or "开发货单" in msg) and "shipment_generate" not in result[
        "intent_hints"
    ]:
        result["intent_hints"].append("shipment_generate")

    if (msg.startswith("发货单") or msg.startswith("送货单") or msg.startswith("出货单")) and len(
        msg
    ) > 5:
        order_patterns = ["桶", "规格", "公斤", "kg", "件", "箱"]
        has_order_info = any(pattern in msg for pattern in order_patterns)
        if has_order_info and not result["tool_key"] and not result["is_negated"]:
            result["primary_intent"] = "shipment_generate"
            result["tool_key"] = "shipment_generate"
            if "shipment_generate" not in result["intent_hints"]:
                result["intent_hints"].append("shipment_generate")

    if result["tool_key"] in (None, "products", "shipments"):
        has_container_and_spec = "桶" in msg and "规格" in msg
        has_number_like = re.search(r"[\d一二三四五六七八九十零〇两]", msg) is not None
        if has_container_and_spec and has_number_like:
            negated = is_negation(
                message,
                action_keywords=_negation_action_keywords.get("shipment_generate", []),
            )
            if not negated:
                result["primary_intent"] = "shipment_generate"
                result["tool_key"] = "shipment_generate"
                if "shipment_generate" not in result["intent_hints"]:
                    result["intent_hints"].append("shipment_generate")

    if result["tool_key"] in (None, "products", "print_label"):
        has_print_kw = ("打印" in msg) or msg.startswith("打印")
        has_model_spec = (
            re.search(r"\d{1,12}\s{0,20}规格\s{0,20}\d{1,12}(?:\.\d{1,6})?", msg) is not None
            or re.search(
                r"\d{1,12}\s{0,20}的\s{0,20}规格\s{0,20}\d{1,12}(?:\.\d{1,6})?",
                msg,
            )
            is not None
            or re.search(r"\d{1,12}规格\d{1,12}(?:\.\d{1,6})?", msg) is not None
        )
        has_container_qty = any(k in msg for k in ["桶", "箱", "件", "公斤", "kg"])
        if has_print_kw and has_model_spec and not has_container_qty and not result["is_negated"]:
            negated = is_negation(
                message,
                action_keywords=_negation_action_keywords.get("shipment_generate", []),
            )
            if not negated:
                result["primary_intent"] = "shipment_generate"
                result["tool_key"] = "shipment_generate"
                if "shipment_generate" not in result["intent_hints"]:
                    result["intent_hints"].append("shipment_generate")

    if result["tool_key"] is None:
        has_order_action = any(
            k in msg for k in ["打印", "发货单", "送货单", "出货单", "开单", "打单"]
        )
        signals = 0
        if ("编号" in msg or "型号" in msg) and re.search(r"\d{3,6}", msg):
            signals += 1
        if "规格" in msg and re.search(r"[\d一二三四五六七八九十零〇两]", msg):
            signals += 1
        if "桶" in msg and re.search(
            r"[\d一二三四五六七八九十零〇两]\s{0,20}桶|桶\s{0,20}[\d一二三四五六七八九十零〇两]",
            msg,
        ):
            signals += 1
        if has_order_action and signals >= 2 and not result["is_negated"]:
            if not is_negation(
                message,
                action_keywords=_negation_action_keywords.get("shipment_generate", []),
            ):
                result["primary_intent"] = "shipment_generate"
                result["tool_key"] = "shipment_generate"
                if "shipment_generate" not in result["intent_hints"]:
                    result["intent_hints"].append("shipment_generate")

    if ("上传" in msg or "导入" in msg or "upload" in msg_lower) and "upload_file" not in result[
        "intent_hints"
    ]:
        result["intent_hints"].append("upload_file")

    if (
        not result["is_negated"]
        and not result["is_negation_intent"]
        and not result["is_greeting"]
        and not result["is_goodbye"]
        and not result["is_help"]
        and not result["is_confirmation"]
        and len(msg) >= 2
    ):
        try:
            from app.domain.shared_services.intent_semantic_router import (
                route_intent,
                semantic_override_max_priority,
                semantic_override_threshold,
            )

            rule_priority = int(result.get("matched_priority") or 0)
            rule_tool = result["tool_key"]
            should_try = not rule_tool or rule_priority < semantic_override_max_priority()
            semantic = route_intent(msg) if should_try else None
            if semantic is not None:
                if not rule_tool:
                    result["primary_intent"] = semantic.intent_id
                    result["tool_key"] = semantic.tool_key
                    result["confidence"] = semantic.score
                    result["intent_source"] = "semantic"
                elif (
                    semantic.tool_key != rule_tool
                    and semantic.score >= semantic_override_threshold()
                ):
                    result["primary_intent"] = semantic.intent_id
                    result["tool_key"] = semantic.tool_key
                    result["confidence"] = semantic.score
                    result["intent_source"] = "semantic_override"
                if result["intent_source"].startswith("semantic"):
                    if semantic.tool_key not in result["intent_hints"]:
                        result["intent_hints"].append(semantic.tool_key)
        except RECOVERABLE_ERRORS as exc:
            logger.warning("intent semantic fallback skipped: %s", exc)

    result["is_likely_unclear"] = (
        len(msg) <= 4
        and not result["is_greeting"]
        and not result["is_goodbye"]
        and not result["primary_intent"]
        and not result["intent_hints"]
    )

    if unit_model_match:
        potential_unit = unit_model_match.group(1)
        model = unit_model_match.group(2)
        try:
            resolved_name = get_service_registry().resolve_purchase_unit_name(potential_unit)
        except RECOVERABLE_ERRORS as exc:
            logger.warning("resolve_purchase_unit skipped: %s", exc)
            resolved_name = None
        if resolved_name is not None:
            result["slots"] = {"unit_name": resolved_name, "model_number": model}
        else:
            result["slots"] = {"unit_name": potential_unit, "model_number": model}
        if (
            result["tool_key"] is None
            and not result["primary_intent"]
            and not result["is_greeting"]
            and not result["is_goodbye"]
            and not result["is_help"]
        ):
            result["primary_intent"] = "products"
            result["tool_key"] = "products"
    elif result["tool_key"] == "products":
        result["slots"] = {"keyword": msg}
    else:
        result["slots"] = {}

    if cache_key:
        # Hybrid recognition enriches its returned dictionary with per-turn data.
        _intent_cache.set(cache_key, deepcopy(result))
    return result
