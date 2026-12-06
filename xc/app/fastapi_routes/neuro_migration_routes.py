"""
Neuro 迁移与分层观测路由（不改变业务契约，仅用于健康检查 / CI / 排障）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

router = APIRouter(prefix="/api/neuro", tags=["neuro-migration"])


@router.get("/migration-smoke")
async def neuro_migration_smoke() -> dict[str, Any]:
    """
    返回 Neuro 栈与 Domain 注册、反射弧、Application 挂钩等自检信息。
    """
    from app.domain.neuro.reflex_arc import IntentReflexArc, ReflexType
    from app.neuro_bus.bus import get_neuro_bus
    from app.neuro_bus.domains.domains_base import get_domain_registry
    from app.neuro_bus.integrations.intent_integration import is_neuro_stack_enabled

    enabled = is_neuro_stack_enabled()
    bus = get_neuro_bus()
    domains: list[str] = []
    reflex_greeting_hit = False
    if enabled:
        domains = list(get_domain_registry().list_domains())
        # Probe the existing implementation in isolation. A diagnostic GET must
        # not publish a business intent or warm the live recognizer cache.
        result = IntentReflexArc().process("你好")
        reflex_greeting_hit = (
            result.triggered
            and result.confidence >= 0.8
            and result.reflex_type is ReflexType.GREETING
        )

    return {
        "neuro_stack_enabled": enabled,
        "bus_running": bool(bus.is_running),
        "registered_domains": domains,
        "registered_domain_count": len(domains),
        "expected_domain_count": 11,
        "reflex_greeting_hit": reflex_greeting_hit,
        "application_layer_hooks": [
            "AIChatApplicationService.process_chat → neuro_notify_chat_received / neuro_notify_chat_completed",
            "ConversationApplicationService.save_message → neuro_notify_conversation_message_saved",
        ],
        "services_layer_hooks": [
            "AIConversationService.chat → AIChatApplicationService.process_chat",
            "AIChatApplicationService.process_chat → configured platform model / LangGraph",
        ],
        "related_http_routes": [
            "/api/neuro/migration-smoke",
            "/api/neurobus/health",
            "/api/neurobus/stats",
            "/api/health (includes neuro summary when enabled)",
        ],
        "trace_environment_variables": [
            "XCAGI_NEURO_HTTP_TRACE",
            "XCAGI_NEURO_HTTP_SAMPLE",
            "XCAGI_NEURO_HTTP_BODY_MAX",
            "XCAGI_NEURO_APP_SAMPLE",
            "XCAGI_NEURO_SERVICE_TRACE",
            "XCAGI_NEURO_DOMAIN_METRICS",
        ],
        "operations_doc": "NEURO_OPERATIONS.md",
    }
