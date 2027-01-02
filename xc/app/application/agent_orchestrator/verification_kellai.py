"""Verify the original customer delivery through existing scoped read endpoints."""

from __future__ import annotations

from urllib.parse import quote

from xcagi_core import delivery_check, delivery_claim

from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash
from app.domain.task_lifecycle.verification_receipt_shape import _report


def original_delivery_receipt(run, step, output: dict) -> dict | None:
    """Find only the original adapter receipt, including the deadline wrapper."""
    from app.application.tools.kellai import delivery_request_id

    if (step.tool_id, step.action) != ("kellai", "send"):
        return None
    receipt = delivery_claim(output, delivery_request_id(run.run_id, step.step_id))
    return receipt if isinstance(receipt, dict) else None


def can_observe_kellai_delivery(run, step, call) -> bool:
    """A stopped unknown delivery can gain evidence, never permission to resend."""
    from app.domain.task_lifecycle.results import execution_result_requires_reconciliation

    return bool(
        step.status == call.status == "failed"
        and call.output.get("success") is False
        and call.output.get("retryable") is False
        and execution_result_requires_reconciliation(call.output)
        and original_delivery_receipt(run, step, call.output)
    )


def delivery_verification_contract(run) -> dict:
    from app.application.kellai_binding_app_service import connection_identity_sha256
    from app.application.tools.kellai import delivery_origin

    return {
        "kellai_connection_sha256": connection_identity_sha256(),
        "kellai_delivery_origin": delivery_origin(run),
    }


def verify_application(output, context):
    """Verify only the request or existing delegation. It proves no provider action."""
    from app.application.tools.kellai import _reception_requester
    from app.domain.shared_services.kellai_binding_store import read_reception_application

    _reception_requester(context)
    fact = read_reception_application(context["_actor_authorization"])
    source = "kellai_reception_application"
    if not fact or output.get("success") is not True or output.get("data") != fact:
        return _report("inconclusive", "kellai_application_unconfirmed", source)
    return _report("verified", "kellai_application_read_back", source,
                   application_id=fact["application_id"], state=fact["status"])


def verify_kellai_delivery(run, step, call, context: dict) -> dict:
    from app.application import kellai_binding_app_service as binding
    from app.application.tools.kellai import delivery_request_id
    from app.infrastructure.kellai_client import KellaiRequestError, request_kellai

    source = "kellai_original_delivery"
    output = call.output
    request_id = delivery_request_id(run.run_id, step.step_id)
    claimed = original_delivery_receipt(run, step, output)
    if claimed is None:
        return _report("failed", "result_delivery_identity_mismatch", source)
    connection = binding.scoped_connection(context=context, scope="messages.send")
    contract = call.metadata.get("verification_contract") or {}
    approved_connection = contract.get("kellai_connection_sha256")
    if (
        not approved_connection
        or binding.connection_identity_sha256(connection) != approved_connection
    ):
        return _report("failed", "result_delivery_connection_changed", source)
    receipt = request_kellai(f"messages/requests/{request_id}", connection).get("data")
    if not isinstance(receipt, dict):
        return _report("inconclusive", "result_delivery_receipt_unavailable", source)
    origin = contract.get("kellai_delivery_origin")
    error = delivery_check(receipt, request_id, claimed, origin)
    if error:
        evidence = {}
        if error in ("failed", "confirmation_pending"):
            evidence["request_id"] = request_id
        if error == "confirmation_pending":
            evidence["delivery_state"] = str(receipt.get("provider_state") or receipt.get("status") or "unknown")
        status = "inconclusive" if error in ("receipt_unavailable", "confirmation_pending") else "failed"
        return _report(status, f"result_delivery_{error}", source, **evidence)
    # A matching provider ID alone does not prove the approved customer,
    # recipient and content. Read the original scoped message projection too.
    connection = binding.scoped_connection(context=context, scope="customer_conversations.read")
    if binding.connection_identity_sha256(connection) != approved_connection:
        return _report("failed", "result_delivery_connection_changed", source)
    params = step.params
    data = request_kellai(
        f"customers/{params['customer_id']}/conversations?message_id="
        f"{quote(str(receipt['message_id']), safe='')}&limit=1",
        connection,
    ).get("data")
    if not isinstance(data, dict) or type(data.get("customer_id")) is not int or data["customer_id"] != params["customer_id"]:
        return _report("inconclusive", "result_delivery_message_unavailable", source)
    rows = data.get("messages")
    messages = [
        row for row in rows if isinstance(row, dict) and row.get("id") == receipt["message_id"]
    ] if isinstance(rows, list) else []
    if len(messages) != 1:
        return _report("inconclusive", "result_delivery_message_unavailable", source)
    message = messages[0]
    metadata = message.get("metadata")
    if (
        not isinstance(metadata, dict)
        or any(metadata.get(f"host_{key}") != value for key, value in (origin or {}).items())
        or metadata.get("delivery_request_id") != request_id
        or metadata.get("provider_message_id") != receipt["provider_message_id"]
        or message.get("direction") != "outbound"
        or type(message.get("customer_id")) is not int
        or any(
            message.get(key) != params[key]
            for key in ("customer_id", "channel_type", "contact_id", "content")
        )
    ):
        return _report("failed", "result_delivery_message_mismatch", source)
    # The receipt and conversation above both project Kellai's local database.
    # Only the provider itself can attest to delivery, even for historical calls.
    try:
        provider = request_kellai(
            f"messages/requests/{request_id}/provider-message", connection
        ).get("data")
    except KellaiRequestError:
        provider = None
    if not isinstance(provider, dict) or provider.get("source") != "chatwoot_api":
        return _report(
            "inconclusive", "result_provider_message_unavailable", source, request_id=request_id
        )
    # The approved Chatwoot address names the gateway, account, inbox and conversation.
    address = ":".join(
        str(provider.get(key) or "")
        for key in ("channel_type", "gateway_id", "account_id", "inbox_id", "conversation_id")
    )
    if (
        provider.get("channel_type") != "chatwoot"
        or provider.get("request_id") != request_id
        or provider.get("provider_message_id") != receipt["provider_message_id"]
        or provider.get("direction") != "outbound"
        or address != params["contact_id"]
        or any(
            provider.get(key) != params[key] for key in ("channel_type", "contact_id", "content")
        )
    ):
        return _report("failed", "result_provider_message_mismatch", source, request_id=request_id)
    state = provider.get("provider_state")
    if state == "failed":
        return _report("failed", "result_delivery_failed", source, request_id=request_id)
    if state not in ("delivered", "read"):
        return _report("inconclusive", "result_delivery_confirmation_pending", source, request_id=request_id)
    return _report(
        "verified",
        "result_verified",
        source,
        request_id=request_id,
        message_id=receipt["message_id"],
        provider_message_id=receipt["provider_message_id"],
        delivery_state=state,
        provider_source=provider["source"],
        approved_params_sha256=canonical_hash(params),
        message_sha256=canonical_hash(
            {key: message[key] for key in ("customer_id", "channel_type", "contact_id", "content")}
        ),
        delivery_verified=True,
    )
