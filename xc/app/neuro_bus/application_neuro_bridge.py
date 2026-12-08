"""
Application / Services 层与 NeuroBus 的同步桥接（无 asyncio 依赖）。

在 ``XCAGI_NEURO_INTENT`` 关闭时全部短路为 no-op。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _stack_on() -> bool:
    try:
        from app.neuro_bus.integrations.intent_integration import is_neuro_stack_enabled

        return is_neuro_stack_enabled()
    except RECOVERABLE_ERRORS:
        return False


def _publish(event_type: str, payload: dict[str, Any], domain: str) -> bool:
    if not _stack_on():
        return False
    try:
        from app.mod_sdk.neuro_bus_runtime import publish_neuro_event_runtime

        return publish_neuro_event_runtime(event_type, payload, domain)
    except RECOVERABLE_ERRORS:
        logger.debug("application_neuro_bridge publish failed", exc_info=True)
        return False


def publish_neuro_event(
    event_type: str,
    payload: dict[str, Any],
    domain: str = "global",
    *,
    runtime_context: dict[str, Any] | None = None,
) -> bool:
    """Publish employee requests with authority from their authenticated producer."""
    from app.domain.employee.events import TRIGGER_KEY_EVENT_MAP

    if event_type in TRIGGER_KEY_EVENT_MAP.values():
        from app.application.employee_runtime.triggers import EVENT_RECEIPT, bind_employee_event

        payload = {key: value for key, value in payload.items() if key != EVENT_RECEIPT}
        if runtime_context is not None and _stack_on():
            payload = bind_employee_event(event_type, payload, runtime_context)
    return _publish(event_type, payload, domain)


def publish_shipment_creation(payload: dict[str, Any]) -> dict[str, Any]:
    """Retain a tenant-bound business command before handing it to the selected bus."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.infrastructure.persistence.shipment_creation_receipt import (
        SHIPMENT_EVENT_ID,
        prepare_shipment_payload,
    )

    try:
        payload = prepare_shipment_payload(payload)
    except (ValueError, SQLAlchemyError) as exc:
        return {
            "success": False,
            "reconciliation_required": True,
            "published": False,
            "message": str(exc) if isinstance(exc, ValueError) else "发货签发未确认",
        }
    accepted = publish_neuro_event("shipment.created", payload, "shipment")
    return {
        "success": accepted,
        "delivery_status": "queued" if accepted else "rejected",
        "published": accepted,
        "event": "shipment.created",
        "event_id": payload[SHIPMENT_EVENT_ID],
        "record_id": None,
        "unit_name": payload["unit_name"],
    }


_APPLICATION_SERVICE_DOMAIN: tuple[tuple[str, str], ...] = (
    ("ShipmentApplicationService", "order"),
    ("ProductImportApplicationService", "product"),
    ("UnitProductsImportService", "product"),
    ("ProductApplicationService", "product"),
    ("PrintApplicationService", "print"),
    ("TemplateApplicationService", "print"),
    ("OCRApplicationService", "ocr"),
    ("CustomerApplicationService", "customer"),
    ("UserApplicationService", "customer"),
    ("UserPreferenceApplicationService", "customer"),
    ("AuthApplicationService", "safety"),
    ("MaterialApplicationService", "product"),
    ("ExcelVectorIngestApplicationService", "ai_service"),
    ("ExcelVectorSearchApplicationService", "ai_service"),
    ("ExtractLogApplicationService", "ai_service"),
    ("FileAnalysisService", "ai_service"),
    ("UserMemoryVectorIngestApplicationService", "ai_service"),
    ("UserMemoryRagApplicationService", "ai_service"),
    ("ApprovalService", "safety"),
)


def resolve_application_domain(service_class_name: str) -> str:
    for cls_name, dom in _APPLICATION_SERVICE_DOMAIN:
        if cls_name == service_class_name:
            return dom
    return "ai_service"


def neuro_trace_app_service_call(
    service_name: str,
    method: str,
    phase: str,
    *,
    duration_ms: float | None = None,
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Application 层通用 trace（phase=start|end|error）。"""
    payload: dict[str, Any] = {
        "service": service_name,
        "method": method,
        "phase": phase,
    }
    if duration_ms is not None:
        payload["duration_ms"] = round(duration_ms, 4)
    if error:
        payload["error"] = error[:500]
    if extra:
        for k, v in list(extra.items())[:24]:
            if isinstance(v, (str, int, float, bool)) or v is None:
                payload[str(k)[:64]] = v
            else:
                payload[str(k)[:64]] = str(type(v).__name__)
    _publish("application.service.trace", payload, resolve_application_domain(service_name))


def neuro_trace_service_call(
    module: str,
    func_name: str,
    phase: str,
    *,
    duration_ms: float | None = None,
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Services 层通用 trace。"""
    try:
        from app.neuro_bus.neuro_trace_config import is_neuro_service_layer_trace_enabled

        if not is_neuro_service_layer_trace_enabled():
            return
    except RECOVERABLE_ERRORS:
        pass
    if not _stack_on():
        return
    payload: dict[str, Any] = {"module": module, "function": func_name, "phase": phase}
    if duration_ms is not None:
        payload["duration_ms"] = round(duration_ms, 4)
    if error:
        payload["error"] = error[:500]
    if extra:
        for k, v in list(extra.items())[:20]:
            if isinstance(v, (str, int, float, bool)) or v is None:
                payload[str(k)[:64]] = v
            else:
                payload[str(k)[:64]] = str(type(v).__name__)
    dom = "intent" if "intent" in module.lower() else "ai_service"
    _publish("service.module.trace", payload, dom)


def _chat_event_identity(user_id: str, context: dict[str, Any] | None) -> dict[str, Any]:
    """Project the admitted turn identity; never treat telemetry as authorization."""
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    ctx = context or {}
    turn_id = str(ctx.get("turn_id") or "").strip()
    if not turn_id:
        return {}
    conversation_id = str(ctx.get("conversation_id") or ctx.get("session_id") or "")
    identity = {
        "turn_id": turn_id,
        "conversation_id": conversation_id,
        "tenant_id": str(ctx.get("tenant_id") or ""),
        "mod_id": str(ctx.get("mod_id") or ctx.get("active_mod_id") or ""),
        "actor_id": str(ctx.get("local_user_id") or ctx.get("actor_id") or user_id),
    }
    return {
        **identity,
        "request_id": canonical_digest(identity),
        "task_id": str(ctx.get("task_id") or ""),
    }


def neuro_notify_chat_received(
    user_id: str,
    message: str,
    source: str | None = None,
    context: dict[str, Any] | None = None,
) -> None:
    """An admitted chat turn entered orchestration."""
    _publish(
        "application.chat.received",
        {
            "user_id": user_id,
            "source": source,
            "message_preview": (message or "")[:500],
            **_chat_event_identity(user_id, context),
        },
        domain="ai_service",
    )


def neuro_notify_chat_completed(
    user_id: str,
    user_message: str,
    response: dict[str, Any],
    context: dict[str, Any] | None = None,
    status: str = "unknown",
) -> None:
    """Orchestration returned, not necessarily a completed business task."""
    history = response.get("history_persistence")
    message_ids = history.get("message_ids") if isinstance(history, dict) else None
    saved_messages = (
        {"message_ids": message_ids}
        if isinstance(history, dict)
        and history.get("status") == "saved"
        and isinstance(message_ids, list)
        and all(type(message_id) is int and message_id > 0 for message_id in message_ids)
        else {}
    )
    _publish(
        "application.chat.completed",
        {
            "user_id": user_id,
            "success": bool(response.get("success", True)),
            "action": response.get("action"),
            "message_preview": (user_message or "")[:200],
            "response_keys": list(response.keys())[:40],
            **_chat_event_identity(user_id, context),
            "run_id": str(response.get("run_id") or response.get("agent_run_id") or ""),
            "execution_state": status,
            **saved_messages,
            "history_status": (
                str(history.get("status") or "unknown")
                if isinstance(history, dict)
                else "not_reported"
            ),
        },
        domain="ai_service",
    )


def neuro_notify_conversation_message_saved(
    session_id: str,
    user_id: str,
    role: str,
    intent: str = "",
    *,
    message_id: int | None = None,
) -> None:
    """Project the committed message row without inventing a turn identity."""
    _publish(
        "application.conversation.message_saved",
        {
            "session_id": session_id,
            "user_id": user_id,
            "role": role,
            "intent": intent,
            **(
                {"message_id": message_id}
                if type(message_id) is int and message_id > 0
                else {}
            ),
        },
        domain="ai_service",
    )


def neuro_notify_intent_resolved(user_id: str, intent_result: dict[str, Any]) -> None:
    """Services 层：一次意图识别结果已定（含 reflex / hybrid / unified）。"""
    _publish(
        "service.intent.resolved",
        {
            "user_id": user_id,
            "intent_source": intent_result.get("intent_source"),
            "primary_intent": intent_result.get("primary_intent")
            or intent_result.get("final_intent"),
            "tool_key": intent_result.get("tool_key"),
            "ai_mode": intent_result.get("ai_mode"),
        },
        domain="intent",
    )


def neuro_notify_ai_model_roundtrip(
    *,
    model: str,
    latency_ms: float | None,
    token_count: int = 0,
    user_id: str = "",
    request_id: str = "",
    run_id: str = "",
    provider_id: str = "",
) -> None:
    """Services 层完成一次主模型推理后可选调用（轻量）。"""
    if not _stack_on():
        return
    try:
        from app.neuro_bus.domains.ai_service_domain import get_ai_service_domain

        get_ai_service_domain().emit_ai_completed(
            request_id=request_id or str(uuid.uuid4()),
            model=model,
            latency_ms=latency_ms,
            token_count=token_count,
            run_id=run_id,
            user_id=user_id,
            provider_id=provider_id,
        )
    except RECOVERABLE_ERRORS:
        logger.debug("neuro_notify_ai_model_roundtrip skipped", exc_info=True)


# --------------------------------------------------------------------------- #
# P2 NeuroBus 迁移：核心业务事件发布（2026-06-20）
# 将双轨/DB-only 服务的关键状态变更通过 NeuroBus 广播，提升采用率。
# --------------------------------------------------------------------------- #


def neuro_notify_customer_changed(
    action: str,
    customer_id: str | int = "",
    customer_name: str = "",
    tenant_id: str = "",
) -> None:
    """客户应用服务：PurchaseUnit 增删改后广播（action=created|updated|deleted）。"""
    _publish(
        "application.customer.changed",
        {
            "action": action,
            "customer_id": str(customer_id),
            "customer_name": (customer_name or "")[:120],
            "tenant_id": tenant_id,
        },
        domain="customer",
    )


def neuro_notify_user_authenticated(
    user_id: str,
    auth_method: str = "",
    success: bool = True,
) -> None:
    """认证应用服务：OIDC/密码登录结果（find-or-create / 更新登录信息后）。"""
    _publish(
        "application.auth.completed",
        {
            "user_id": str(user_id),
            "auth_method": auth_method,
            "success": success,
        },
        domain="safety",
    )


def neuro_notify_user_changed(
    action: str,
    user_id: str | int = "",
    username: str = "",
) -> None:
    """用户应用服务：User 增删改后广播（action=created|updated|deleted）。"""
    _publish(
        "application.user.changed",
        {
            "action": action,
            "user_id": str(user_id),
            "username": (username or "")[:120],
        },
        domain="customer",
    )


def approval_event_identity(row: Any, *, include_run: bool = False) -> dict[str, Any]:
    """Project persisted approval identity only; this is not an authorization check."""
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    identity: dict[str, Any] = {}
    for source, target in (
        ("id", "approval_row_id"),
        ("tenant_id", "tenant_id"),
        ("flow_id", "flow_id"),
        ("applicant_id", "applicant_id"),
    ):
        value = getattr(row, source, None)
        if type(value) is int and value > 0:
            identity[target] = str(value)
    request_no = getattr(row, "request_no", None)
    if isinstance(request_no, str) and request_no.strip():
        identity["approval_request_no"] = request_no
    if all(key in identity for key in ("tenant_id", "approval_row_id", "approval_request_no")):
        identity["request_id"] = canonical_digest(
            {
                "kind": "approval",
                "tenant_id": identity["tenant_id"],
                "request_no": identity["approval_request_no"],
            }
        )
    if include_run and getattr(row, "business_type", None) == "workflow_tool" and _stack_on():
        from app.utils.operational_errors import BOUNDARY_ERRORS

        try:
            identity.update(_approval_run_identity(row, identity))
        except BOUNDARY_ERRORS:
            logger.debug("approval run observation unavailable")
    return identity


def neuro_notify_approval_changed(
    action: str,
    approval_id: str | int = "",
    flow_id: str | int = "",
    decision: str = "",
    *,
    persisted_identity: dict[str, Any] | None = None,
) -> bool:
    """审批服务：审批请求创建/决议后广播（action=created|approved|rejected|timeout）。"""
    return _publish(
        "application.approval.changed",
        {
            "flow_id": str(flow_id),
            **(persisted_identity or {}),
            "action": action,
            "approval_id": str(approval_id),
            "decision": decision,
        },
        domain="safety",
    )


def _approval_run_identity(row: Any, identity: dict[str, Any]) -> dict[str, Any]:
    """Read an original SQL run only when both ledgers name the same approval."""
    import json

    from app.application.agent_orchestrator.run_repository import (
        SQLAlchemyAgentRunRepository,
        get_agent_run_repository,
    )
    from app.application.workflow.approval_persistence import SNAPSHOT_KEY

    if (
        row.business_type != "workflow_tool"
        or not identity.get("request_id")
        or not identity.get("applicant_id")
    ):
        return {}
    try:
        business = json.loads(row.business_data or "{}")
    except (TypeError, ValueError):
        return {}
    snapshot = business.get(SNAPSHOT_KEY) if isinstance(business, dict) else None
    if not isinstance(snapshot, dict) or str(snapshot.get("tenant_id")) != identity["tenant_id"]:
        return {}
    context = snapshot.get("runtime_context")
    if not isinstance(context, dict):
        return {}
    checkpoint = context.get("cross_module_checkpoint")
    checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
    run_id = snapshot.get("agent_run_id") or checkpoint.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return {}
    repo = get_agent_run_repository()
    if not isinstance(repo, SQLAlchemyAgentRunRepository):
        return {}
    run = repo.get(run_id)
    if run is None or run.run_id != run_id or str(run.user_id) != identity["applicant_id"]:
        return {}
    runtime = run.metadata.get("runtime_context")
    if not isinstance(runtime, dict) or str(runtime.get("tenant_id")) != identity["tenant_id"]:
        return {}
    request_no = identity["approval_request_no"]
    row_id = run.metadata.get("approval_request_db_id")
    if row_id is not None and str(row_id) != identity["approval_row_id"]:
        return {}
    receipt = run.metadata.get("approval_receipt")
    receipt = receipt if isinstance(receipt, dict) else {}
    if (
        run.metadata.get("approval_request_id") != request_no
        and receipt.get("approval_request_id") != request_no
    ):
        return {}
    if checkpoint and runtime.get("cross_module_checkpoint") != checkpoint:
        return {}
    node = snapshot.get("node")
    if not isinstance(node, dict):
        return {}
    step_id = snapshot.get("approved_step_id") or node.get("node_id")
    matches = [
        step
        for step in run.steps
        if step_id in (step.step_id, step.node_id)
        and step.node_id == node.get("node_id")
        and step.tool_id == node.get("tool_id")
        and step.action == node.get("action")
        and step.params == node.get("params")
    ]
    if len(matches) != 1:
        return {}
    result: dict[str, Any] = {"run_id": run.run_id}
    task = run.metadata.get("task_context")
    if isinstance(task, dict):
        for key in ("task_id", "turn_id", "conversation_id"):
            if isinstance(task.get(key), str) and task[key]:
                result[key] = task[key]
    # Only the life identity frozen at authenticated employee event admission
    # is an original fact. Never infer historical identity from today's owner.
    binding = runtime.get("_employee_event_binding")
    if (
        runtime.get("source") == "employee_trigger"
        and isinstance(binding, dict)
        and isinstance(binding.get("life_id"), str)
        and binding["life_id"]
    ):
        result["life_id"] = binding["life_id"]
    return result


def approval_creation_event_id(identity: dict[str, Any]) -> str | None:
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    if identity.get("request_id") and identity.get("approval_row_id"):
        return canonical_digest(
            {
                "kind": "approval.created",
                "request_id": identity["request_id"],
                "row_id": identity["approval_row_id"],
            }
        )
    return None


def notify_committed_approval(row: Any, *, actor_id: int, action: str | None = None) -> bool:
    """Observe an already committed workspace decision without affecting it."""
    from app.utils.operational_errors import BOUNDARY_ERRORS

    if not _stack_on():
        return False
    try:
        from app.mod_sdk.neuro_bus_runtime import _approval_creation

        keyed_creation = action == "created" and str(row.request_no).startswith("APRI-")
        identity = approval_event_identity(row, include_run=not keyed_creation)
        if type(actor_id) is int and actor_id > 0:
            identity["actor_id"] = str(actor_id)
        event_id = approval_creation_event_id(identity) if keyed_creation else None
        binding = (identity["request_id"], event_id) if event_id else None
        token = _approval_creation.set(binding)
        try:
            return neuro_notify_approval_changed(
                action or str(row.status),
                approval_id=identity.get("approval_row_id", ""),
                persisted_identity=identity,
            )
        finally:
            _approval_creation.reset(token)
    except BOUNDARY_ERRORS:
        logger.debug("committed approval observation unavailable")
        return False


def neuro_notify_products_imported(
    count: int = 0,
    customer_id: str = "",
    source: str = "",
) -> None:
    """单位产品导入服务：批量导入完成后广播。"""
    _publish(
        "application.products.imported",
        {
            "count": count,
            "customer_id": customer_id,
            "source": source,
        },
        domain="product",
    )


def neuro_notify_transaction_changed(
    action: str,
    transaction_id: str | int = "",
    amount: float = 0.0,
    txn_type: str = "",
) -> bool:
    """财务应用服务：FinancialTransaction 增改后广播（action=created|updated）。"""
    return _publish(
        "application.finance.transaction_changed",
        {
            "action": action,
            "transaction_id": str(transaction_id),
            "amount": amount,
            "txn_type": txn_type,
        },
        domain="finance",
    )


def neuro_notify_tenant_changed(
    action: str,
    tenant_id: str = "",
    tenant_name: str = "",
) -> None:
    """租户订阅服务：租户创建/更新后广播。"""
    _publish(
        "application.tenant.changed",
        {
            "action": action,
            "tenant_id": tenant_id,
            "tenant_name": (tenant_name or "")[:120],
        },
        domain="customer",
    )


def neuro_notify_im_message_sent(
    conversation_id: str | int = "",
    sender_id: str = "",
    message_type: str = "",
) -> None:
    """IM 应用服务：消息发送后广播。"""
    _publish(
        "application.im.message_sent",
        {
            "conversation_id": str(conversation_id),
            "sender_id": sender_id,
            "message_type": message_type,
        },
        domain="im",
    )
