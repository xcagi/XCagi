"""Kellai tools use the existing Agent approval, account and channel boundaries."""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import quote

from app.application import kellai_binding_app_service as binding
from app.domain.shared_services import service_failure, service_success
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
from app.infrastructure.kellai_client import KellaiRequestError, request_kellai


def _reception_requester(context):
    from app.application.tools.mcp.input_grants import live_input_owner

    if not live_input_owner(context):
        raise binding.KellaiAuthorizationError("仅限本机主管理员申请接待委托")
    return binding.reception_owner(context)


def _connection(context: dict[str, Any], action: str) -> dict[str, Any]:
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    spec = get_tool_action_spec("kellai", action)
    scope = str((spec.policy if spec else {}).get("provider_scope") or "")
    if not scope:
        raise binding.KellaiAuthorizationError("客来来能力未登记")
    return binding.scoped_connection(context=context, scope=scope)


def connection_scope(context: dict[str, Any], action: str) -> dict[str, Any]:
    """Stable approval identity, with no credential or provider endpoint disclosure."""
    try:
        if action == "request_reception":
            actor = _reception_requester(context)
            return {"available": True, "user_id": str(actor.id), "tenant_id": str(actor.tenant_id)}
        connection = _connection(context, action)
    except (AgentModAuthorizationError, binding.KellaiAuthorizationError):
        return {"available": False}
    return {
        "available": True,
        "connection_id": str(connection["connection_id"]),
        "user_id": str(connection["xcmax_user_id"]),
        "tenant_id": str(connection.get("xcmax_tenant_id") or ""),
        "provider_actor_id": str((connection.get("authorized_by") or {}).get("id") or ""),
        "scopes": sorted(connection.get("authorized_scopes") or []),
    }


def delivery_request_id(run_id: str, step_id: str) -> str:
    """Stable original action identity; this grants no permission to send."""
    return "agent_" + hashlib.sha256(f"{run_id}:{step_id}".encode()).hexdigest()[:48]


def delivery_origin(run) -> dict[str, str]:
    """Correlate a provider receipt without disclosing a bearer grant or session."""
    from app.application.agent_orchestrator.task_context import task_id_of_run

    receipt = run.metadata.get("approval_receipt") or {}
    return {
        "task_id": task_id_of_run(run),
        "approval_id": str(receipt.get("grant_id") or receipt.get("approval_request_id") or ""),
    }


def require_original_send_approval(run, step) -> None:
    """Recheck the durable consumption or original approved plan, including for readback."""
    from app.application.agent_orchestrator.approval_grant import _params_hash

    receipt = run.metadata.get("approval_receipt") or {}
    if receipt.get("grant_id"):
        from app.db import HostSessionLocal
        from app.db.models.agent_approval import AgentApprovalConsumption

        with HostSessionLocal() as db:
            consumption = db.get(AgentApprovalConsumption, receipt["grant_id"])
            if (
                consumption is None
                or consumption.run_id != run.run_id
                or consumption.step_id != step.step_id
                or receipt.get("params_sha256") != _params_hash(step)
            ):
                raise PermissionError("发送审批凭据无效")
    elif receipt.get("approval_request_id"):
        from app.application.workflow.approval_persistence import (
            load_workflow_snapshot_for_execution,
        )
        from app.application.workflow.workflow_types import plan_fingerprint, plan_from_dict

        snapshot = load_workflow_snapshot_for_execution(receipt["approval_request_id"])
        approved = plan_from_dict(snapshot.get("plan")) if snapshot else None
        plan = plan_from_dict(run.metadata.get("plan"))
        node = (
            next((item for item in plan.nodes if item.node_id == step.node_id), None)
            if plan
            else None
        )
        if (
            not snapshot
            or snapshot.get("agent_run_id") != run.run_id
            or snapshot.get("approved_step_id") not in {step.step_id, step.node_id}
            or approved is None
            or plan is None
            or plan_fingerprint(approved) != plan_fingerprint(plan)
            or receipt.get("plan_sha256") != plan_fingerprint(plan)
            or node is None
            or (node.tool_id, node.action, node.params) != ("kellai", "send", step.params)
        ):
            raise PermissionError("发送审批计划已变化")
    else:
        raise PermissionError("缺少发送审批凭据")


def _approved_delivery(
    params: dict[str, Any],
    context: dict[str, Any],
    connection: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Revalidate the persisted approved action, never model-supplied approval flags."""
    from app.application.agent_orchestrator.approval_grant import (
        approval_scope_matches,
        execution_scope_claims,
    )
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository

    run = get_agent_run_repository().get(str(context.get("run_id") or ""))
    if run is None or run.user_id != str(context.get("user_id") or ""):
        raise PermissionError("发送需要当前账号的已批准任务")
    stored_context = run.metadata.get("runtime_context") or {}
    step = next((item for item in run.steps if item.step_id == context.get("step_id")), None)
    receipt = run.metadata.get("approval_receipt") or {}
    connection_digest = binding.connection_identity_sha256(connection)
    if (
        run.status not in {"running", "queued", "retrying"}
        or str(stored_context.get("tenant_id") or "") != str(context.get("tenant_id") or "")
        or step is None
        or (step.tool_id, step.action, step.params) != ("kellai", "send", params)
        or (receipt.get("step_id"), receipt.get("tool_id"), receipt.get("action"))
        != (step.step_id, "kellai", "send")
        or not receipt.get("approved_by")
        or not connection_digest
        or receipt.get("kellai_connection_sha256") != connection_digest
        or not approval_scope_matches(run, step)
        or any(
            receipt.get(key) != value
            for key, value in execution_scope_claims(context, "kellai", "send").items()
        )
    ):
        raise PermissionError("发送内容或收件人与已批准任务不一致")
    require_original_send_approval(run, step)
    return {
        "client_request_id": delivery_request_id(run.run_id, step.step_id),
        **delivery_origin(run),
    }


def _inbound_message(customer_id: int, original: dict, connection: dict) -> dict:
    path = (
        f"customers/{customer_id}/conversations?message_id={quote(original['id'], safe='')}&limit=1"
    )
    result = request_kellai(path, connection, None)
    data = result.get("data")
    if isinstance(data, dict) and result.get("success") is True:
        rows = data.get("messages")
        if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
            message = rows[0]
            if (
                type(data.get("customer_id")) is int
                and type(message.get("customer_id")) is int
                and data["customer_id"] == message["customer_id"] == customer_id
                and message.get("direction") == "inbound"
                and all(
                    message.get(key) == original[key]
                    for key in ("id", "channel_type", "contact_id")
                )
            ):
                return result
    return service_failure(
        error_code="kellai_inbound_message_unconfirmed",
        message="未核实指定客户、渠道、联系人和入站消息编号",
    )


def execute_kellai(action: str, params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from app.application.agent_orchestrator.tool_spec import validate_tool_call

    validation = validate_tool_call("kellai", action, params)
    if not validation.ok:
        return service_failure(error_code=validation.error_code, message=validation.message)
    request_id = ""
    try:
        if action == "request_reception":
            from app.domain.shared_services import kellai_binding_store as wallet
            from app.domain.shared_services.kellai_credentials import KellaiCredentialError

            actor = _reception_requester(context)
            try:
                pending = binding.start_pairing(
                    actor=actor.id, tenant_id=str(actor.tenant_id),
                    reception_actor=context["_actor_authorization"],
                    requested_scopes=[wallet.RECEPTION],
                )
            except KellaiCredentialError:
                return service_failure(error_code="kellai_vault_unavailable", message="客来来系统凭据存储未确认")
            except ValueError:
                return service_failure(error_code="kellai_pairing_conflict", message="请先核对原账号授权")
            return service_success(data=pending, message="仅查询或申请客来来接待授权，未证明渠道接通")
        connection = _connection(context, action)
        body = None
        if action == "discover_reception":
            from app.application.kellai_reception import discover

            return service_success(data=discover(connection))
        if action == "prepare_owner_notification":
            from app.application.agent_orchestrator import AgentOrchestrator
            from app.application.agent_orchestrator.kellai_owner_notification import (
                prepare_owner_notification,
            )
            from app.application.agent_orchestrator.run_repository import get_agent_run_repository

            repository = get_agent_run_repository()
            source = repository.get(params["run_id"])
            if source is None:
                return service_failure(error_code="owner_notification_source_unavailable")
            try:
                send = prepare_owner_notification(
                    source,
                    params["event_id"],
                    context=context,
                    repository=repository,
                    orchestrator=AgentOrchestrator(repository=repository),
                )
            except ValueError:
                return service_failure(error_code="owner_notification_source_unavailable")
            return service_success(data={"notification_run_id": send.run_id, "status": send.status})
        if action == "send":
            origin = _approved_delivery(params, context, connection)
            request_id = origin["client_request_id"]
            body = {**params, **origin}
            if "owner_notification" in params:
                from app.application.agent_orchestrator.kellai_owner_notification import (
                    guard_owner_notification,
                )

                guard_owner_notification(params, context)
                connection["expected_owner_binding_id"] = params["owner_notification"][
                    "owner_binding_id"
                ]
                body.pop("owner_notification")
            if "owner_question" in params:
                from app.application.agent_orchestrator.kellai_owner_question import (
                    register_owner_question,
                )

                register_owner_question(params, context, request_id)
                body.pop("owner_question")
            path = "messages/send"
        elif action == "receipt":
            path = f"messages/requests/{params['client_request_id']}"
        elif action == "conversations":
            if "inbound_message" in params:
                return _inbound_message(
                    params["customer_id"], params["inbound_message"], connection
                )
            path = (
                f"customers/{params['customer_id']}/conversations?limit={params.get('limit', 30)}"
            )
        elif action == "customers":
            path = f"customers?limit={params.get('limit', 50)}"
        elif action == "data_status":
            path = "data-status"
        else:
            path = "channels"
        result = request_kellai(path, connection, body)
        if action in {"send", "receipt"}:
            data = result.get("data")
            if not isinstance(data, dict):
                raise KellaiRequestError("客来来回执无效，请查询原请求回执", 502)
            status = str(data.get("status"))
            provider_state = data.get("provider_state")
            visible_status = (
                provider_state
                if status == "accepted"
                and isinstance(provider_state, str)
                and provider_state in {"sent", "delivered", "read", "failed"}
                else status
            )
            accepted = status in {"accepted", "delivered"} and visible_status != "failed"
            uncertain = status in {"sending", "unknown"} or bool(
                data.get("reconciliation_required")
                or data.get("requires_reconciliation")
                or data.get("outcome") == "unknown"
                or data.get("ok") is False
                or accepted
                and (data.get("error") or data.get("error_code"))
            )
            output = {
                "success": accepted and action != "send" and not uncertain,
                # Provider acceptance/delivery is a domain receipt, not an
                # execution envelope. Keep the full original receipt for the
                # host's independent readback; acceptance alone cannot pass it.
                "data": {"request_id": data.get("request_id"), "delivery_receipt": data},
                "message": {
                    "accepted": "渠道已受理，尚无送达确认",
                    "sent": "渠道已发送，尚无送达确认",
                    "delivered": "渠道确认送达",
                    "read": "渠道确认已读",
                    "failed": "渠道确认发送失败",
                    "requires_desktop_execution": "此渠道需要在客来来桌面端执行，当前请求未外发",
                }.get(visible_status, f"渠道状态：{status}"),
                "retryable": False,
                **({"outcome": "unknown", "reconciliation_required": True} if uncertain else {}),
            }
            if action == "send":
                # Acknowledgement is only a pending original execution receipt.
                # The host's frozen contract and independent GETs verify delivery.
                output.update(
                    execution_state="unknown" if uncertain else "pending" if accepted else "failed",
                    request_id=request_id,
                    connection_scope=connection_scope(context, action),
                    provider_receipt=data,
                )
                if accepted and not uncertain:
                    output["message"] = "渠道回执待独立核验；保留原请求，不重新发送。"
            return output
        return result
    except AgentModAuthorizationError:
        return service_failure(
            error_code="tool_identity_required", message="客来来工具需要当前账号的有效登录绑定"
        )
    except binding.KellaiAuthorizationError as exc:
        return service_failure(error_code="kellai_scope_required", message=str(exc))
    except PermissionError as exc:
        return service_failure(error_code="approval_required", message=str(exc))
    except KellaiRequestError as exc:
        return {
            "success": False,
            "error_code": "kellai_unavailable",
            "message": str(exc),
            "retryable": False,
            **(
                {
                    "outcome": "unknown",
                    "execution_state": "unknown",
                    "request_id": request_id,
                    "reconciliation_required": True,
                    "data": {
                        "request_id": request_id,
                        "delivery_receipt": {"request_id": request_id, "status": "unknown"},
                    },
                }
                if request_id
                else {}
            ),
        }
