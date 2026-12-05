"""Normalize completed responses and publish one best-effort roundtrip observation."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from app.infrastructure.llm import modstore_response_normalize as _normalization
from app.infrastructure.modstore_transport import MarketModelError, safe_route_metadata
from app.utils.operational_errors import RECOVERABLE_ERRORS

from .protocols import Connection, Payload, ResponsePorts, Route

absorb_stream_payload = _normalization.absorb_stream_payload
normalize_collected_stream = _normalization.normalize_collected_stream
normalize_market_chat_response = _normalization.normalize_market_chat_response


def _response_status_code(response: object, default: int = 200) -> int:
    raw = getattr(response, "status_code", default)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return default


def market_response_error(response: Any, status: int) -> MarketModelError:
    try:
        data = response.json()
    except (ValueError, AttributeError):
        data = {}
    detail = data.get("detail", data) if isinstance(data, dict) else {}
    return MarketModelError({"status": status, "route_metadata": safe_route_metadata(detail)})


def neuro_notify_ai_model_roundtrip(
    *, model: str, latency_ms: float, token_count: int, user_id: str
) -> None:
    from app.neuro_bus.application_neuro_bridge import neuro_notify_ai_model_roundtrip as notify

    notify(model=model, latency_ms=latency_ms, token_count=token_count, user_id=user_id)


def finish_completion(
    result: Payload,
    connection: Connection,
    route: Route,
    latency_ms: float,
    ports: ResponsePorts,
) -> Payload:
    used_provider = str(result.get("provider") or route[0])
    used_model = str(result.get("model") or route[1])
    try:
        raw_usage = result.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        try:
            count = int(usage.get("total_tokens") or 0)
        except (TypeError, ValueError):
            count = 0
        ports.notify(
            model=f"modstore:{used_provider}/{used_model}",
            latency_ms=latency_ms,
            token_count=count,
            user_id=str(connection.user_id or ""),
        )
    except RECOVERABLE_ERRORS:
        pass
    ports.logger.info(
        "[Modstore] 调用成功 [%.0fms], %s/%s key_source=%s billed=%s",
        latency_ms,
        used_provider,
        used_model,
        result.get("key_source", "unknown"),
        result.get("billed", False),
    )
    return ports.normalize(result, used_provider, used_model)


def _to_openai_object(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(**{k: _to_openai_object(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_to_openai_object(v) for v in value]
    return value


def _normalize_stream_choice(choice: dict[str, Any]) -> dict[str, Any]:
    if "delta" in choice:
        return choice
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    delta: dict[str, Any] = {}
    if not isinstance(message, dict):
        message = {}
    if message.get("content"):
        delta["content"] = message.get("content")
    if message.get("tool_calls"):
        delta["tool_calls"] = message.get("tool_calls")
    return {
        "index": choice.get("index", 0),
        "delta": delta,
        "finish_reason": choice.get("finish_reason"),
    }


def _platform_stream_payload_to_openai_chunk(data: str) -> dict[str, Any] | None:
    raw_text = (data or "").strip()
    if not raw_text or raw_text == "[DONE]":
        return None
    try:
        raw = json.loads(raw_text)
    except json.JSONDecodeError:
        return {"choices": [{"delta": {"content": raw_text}, "finish_reason": None}]}

    if isinstance(raw, dict) and (
        raw.get("type") == "error" or raw.get("ok") is False or raw.get("success") is False
    ):
        raise MarketModelError(raw)

    if isinstance(raw, dict) and raw.get("choices"):
        choices = raw.get("choices") or []
        return {
            **{
                key: raw[key] for key in ("id", "object", "created", "model", "usage") if key in raw
            },
            **({"route_metadata": route} if (route := safe_route_metadata(raw)) else {}),
            "choices": [
                _normalize_stream_choice(c if isinstance(c, dict) else {}) for c in choices
            ],
        }

    if isinstance(raw, dict):
        content = raw.get("content") or raw.get("text") or raw.get("delta") or ""
        delta: dict[str, Any] = {}
        if content:
            delta["content"] = str(content)
        tool_calls = raw.get("tool_calls")
        if tool_calls:
            delta["tool_calls"] = tool_calls
        finish_reason = raw.get("finish_reason")
        route = safe_route_metadata(raw)
        if delta or finish_reason or route:
            return {
                "choices": [{"delta": delta, "finish_reason": finish_reason}]
                if delta or finish_reason
                else [],
                **({"route_metadata": route} if route else {}),
            }

    return None


def _market_sse_payload_has_content(data: str) -> bool:
    """True when a market SSE data payload carries visible delta content."""
    try:
        chunk = _platform_stream_payload_to_openai_chunk(data)
    except ValueError:
        return False
    if not chunk:
        return False
    for choice in chunk.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if isinstance(delta, dict) and delta.get("content"):
            return True
    return False
