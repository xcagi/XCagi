from __future__ import annotations

import math
import time
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from xcagi_core import QUERY_IDENTITY_FIELDS as _QUERY_IDENTITY_FIELDS
from xcagi_core import (
    bind_tool_arguments,
    employee_scope_matches,
    executor_deadline,
    executor_employee_call,
    executor_failure,
    executor_interruption,
    executor_output,
    executor_receipt,
    executor_settlement,
    executor_unknown,
    executor_validation_failure,
    requires_sql_tenant,
    reviewed_query_policy,
    tool_claim_route,
    tool_dispatch_route,
    tool_query_route,
    tool_write_policy,
)

from app.application.agent_orchestrator.param_references import (
    UNRESOLVED_CODE,
    host_reference_params,
    unresolved_placeholders,
)
from app.application.agent_orchestrator.run_models import AgentStep
from app.application.agent_orchestrator.tool_spec import (
    ToolActionSpecV2,
    execution_tool_identity,
    get_tool_action_spec,
    validate_schema_object,
    validate_tool_call,
    validate_tool_result,
)
from app.application.agent_orchestrator.verification_cognition import (
    normalize_tool_execution_result,
    plan_admission_receipt,
)
from app.application.agent_orchestrator.worker_repository import WorkerLeaseLost
from app.application.tool_execution_deadline import (
    invocation_deadline,
    invocation_requires_reconciliation,
)
from app.domain.shared_services import service_failure
from app.domain.task_lifecycle.failure_protocol import failure_details, recovery_decision
from app.domain.task_lifecycle.results import (
    StepOutputs,
    execution_result_proven_not_executed,
)
from app.request_active_mod_ctx import without_request_active_mod
from app.utils.deployment import env_flag
from app.utils.operational_errors import (
    BOUNDARY_ERRORS,
    RECOVERABLE_ERRORS,
    operational_failure_category,
)
from app.utils.path_io.json_records import canonical_digest

_NOT_STARTED = service_failure(retryable=False, execution_status="not_started")
_UNKNOWN = service_failure(outcome="unknown", retryable=False, reconciliation_required=True)
_UNKNOWN_MESSAGES = {
    "tool_worker_exited": "工具进程已退出且未返回最终回执，请核对原任务的业务结果，勿重复提交。",
    "tool_timeout_unknown": "工具超时，业务结果未知；必须核对原调用，不可自动重试",
    "tool_result_unknown": "工具已返回，但业务结果尚未确认；请核对原调用，不可自动重试",
}


def _tool_failure(error_code: str, **details: Any) -> dict[str, Any]:
    return {"success": False, "error_code": error_code, **details}


def _not_started(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {**_NOT_STARTED, "error_code": code, "message": message, **extra}


def tool_rate_window(context, tool_id, action):
    """Shared admission identity and quota for the executor and read-only availability checks."""
    tenant = context.get("tenant_id") or context.get("user_id") or "shared"
    return str(tenant), f"agent-tool:{tool_id}.{action}", 120, 60


def _guard_refusal(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return _pre_dispatch_refusal(_not_started(code, message, **extra))


def _unknown_receipt(result: dict[str, Any]) -> bool:
    return bool(executor_unknown(result, StepOutputs))


def _query_failure(code: str) -> dict[str, Any]:
    return _tool_failure(code, outcome="unknown", retryable=False, message="查询未能在已授权数据范围内完成")


def _reviewed_query_tenant(
    spec: ToolActionSpecV2 | None, params: dict[str, Any], context: dict[str, Any]
) -> tuple[int | None, dict[str, Any] | None]:
    """Explicit audited action policies, not a generic read-only authorization lane."""
    from fastapi import HTTPException

    from app.domain.shared_services.auth_service import get_auth_service
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
    from app.infrastructure.auth.business_scope_gate import check_owned_business_permission

    try:
        actor = _bound_actor(context)
    except AgentModAuthorizationError:
        return None, _query_failure("tool_identity_required")
    if not _QUERY_IDENTITY_FIELDS.isdisjoint(params):
        return None, _query_failure("tool_identity_override")
    if spec is None:
        return None, _query_failure("tool_contract_unavailable")
    reviewed, permission, _ = reviewed_query_policy(
        spec.tool_id, spec.action, params.get("entity") == "products"
    )
    if not reviewed:
        return None, _query_failure("tool_contract_unavailable")
    if permission is not None:
        try:
            tenant = check_owned_business_permission(actor, permission)
            if str(context.get("tenant_id")) != str(tenant):
                return None, _query_failure("tool_scope_unavailable")
        except HTTPException:
            return None, _query_failure("tool_permission_denied")
    elif spec.permission not in get_auth_service().get_user_permissions(actor):
        return None, _query_failure("tool_permission_denied")
    # _bound_actor verifies the signed execution tenant. Never choose an ambient
    # or default tenant to turn a hidden/empty result into confirmed absence.
    tenant_text = str(context.get("tenant_id") or "")
    if not tenant_text.isdigit() or (tenant_id := int(tenant_text)) <= 0:
        return None, _query_failure("tool_scope_unavailable")
    return tenant_id, None


def _dispatch_reviewed_query(tool_id: str, action: str, params: dict):
    from app.application.facades.tools_facade import execute_registered_workflow_tool
    from app.utils.json_safe import json_safe
    from app.utils.operational_errors import INFRA_TRANSIENT

    try:
        result = execute_registered_workflow_tool(tool_id, action, params)
        # Product prices may be Decimal in the service's original response.
        return json_safe(result) if tool_id in {"products", "business_db"} else result
    except (WorkerLeaseLost, TimeoutError, PermissionError):
        # Includes observation/receipt-persistence timeouts. Preserve their owner
        # cancellation and cleanup semantics; never reinterpret them as absence.
        raise
    except INFRA_TRANSIENT:
        return _query_failure("tool_exception")


_catalog_context: ContextVar[tuple[str, str, dict[str, Any]] | None] = ContextVar(
    "controlled_catalog_dispatch", default=None
)


def controlled_tool_context(tool_id, action):
    held = _catalog_context.get()
    return dict(held[2]) if held and held[:2] == (tool_id, action) else None


def _execute_catalog(
    step: AgentStep, params: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any]:
    from app.application.agent_orchestrator import catalog_product_edit as edit
    from app.application.agent_orchestrator.business_action_ledger import BusinessActionLedger
    from app.application.agent_orchestrator.business_write_guard import recheck_worker_claim
    from app.application.dataset_rag.store_identity import StoreIdentityError
    from app.application.tool_execution_deadline import check_invocation_deadline
    from app.desktop_runtime.database_generation_registry import GenerationObservationError
    from app.infrastructure.tenant_scope import tenant_scope
    from app.mod_sdk import catalog_product_store as store

    if not _QUERY_IDENTITY_FIELDS.isdisjoint(step.params) or any(
        k.startswith("_catalog") for k in context
    ):
        return _query_failure("catalog_identity_override")
    claim = None
    factory = None
    ledger = BusinessActionLedger(session_factory=edit.repository()._session_factory)
    try:
        if edit.existing_action(params, context):
            # Historical evidence does not require a new worker or permit HOST
            # reconciliation writes. UNKNOWN remains non-replayable.
            return store.verify_catalog_action(params, context)
        principal, _, _ = edit.trusted_original(params, context, writing=True)
        check_invocation_deadline()
        # Source -> HOST is the effect path's existing lock order. Obtain the
        # source before claiming, so a concurrent reader cannot strand a fresh
        # ledger owner between claim and effect. Only this server write waits.
        factory = store.factory_for(principal, lock_timeout=5)
        with tenant_scope(int(principal.tenant_id)), factory.guard():
            check_invocation_deadline()
            recheck_worker_claim()
            edit.trusted_original(params, context, writing=True)
            with edit.source_claim_admission(factory, params, context):
                claim, existing = ledger.claim(step.tool_id, step.action, params, context)
            if existing is None:
                held = {
                    **context,
                    "_catalog_claim_owner": claim.owner,
                    "_controlled_params_sha256": canonical_digest(params),
                }
                token = _catalog_context.set((step.tool_id, step.action, held))
                try:
                    store.execute_catalog_price(params, step.action, source_factory=factory)
                finally:
                    _catalog_context.reset(token)
        # Existing claims still never dispatch; source-independent readback runs
        # after releasing the physical effect lock, not under a recursive lock.
        return store.verify_catalog_action(params, context, release=existing is None)
    except (WorkerLeaseLost, TimeoutError, PermissionError):
        raise
    except RECOVERABLE_ERRORS + (GenerationObservationError, StoreIdentityError):
        if claim is not None:
            try:
                ledger.mark_unknown(claim, context)
            except RECOVERABLE_ERRORS:
                pass  # Lost session/claim leaves original durable claim non-replayable.
        return {**_query_failure("catalog_verification_required"), "reconciliation_required": True}
    finally:
        if factory is not None:
            factory.engine.dispose()


def _employee_runtime_gate_denial(
    tool_id: str, action: str, params: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any] | None:
    """Rebuild the original employee gate before a persisted child effect."""
    parent_id = str(context.get("parent_run_id") or "")
    employee_bound = bool(context.get("_employee_gate_contract"))
    if not parent_id and not employee_bound:
        return None
    denied = _not_started(
        "employee_gate_denied", "原员工工具或工作空间授权无法恢复，未执行本次操作"
    )
    try:
        from app.application.agent_orchestrator.run_repository import get_agent_run_repository

        repository = get_agent_run_repository()
        parent = repository.get(parent_id) if parent_id else None
        allowed_actions = None
        if employee_bound:
            # Explicit employee plans have no model parent. The persisted
            # canonical run binds the same employee gate for initial dispatch,
            # approval, and recovery; caller context alone cannot opt into it.
            from app.application.employee_runtime import task_continuity as continuity

            current = repository.get(str(context.get("run_id") or ""))
            plan = (current.metadata.get("plan") or {}) if current else {}
            binding = plan.get("metadata") or {}
            if binding.get("employee_continuity_protocol") == continuity.CANONICAL_PROTOCOL:
                if not executor_employee_call(
                    current, context, continuity.SOURCE, (tool_id, action, params),
                    validate_tool_call, canonical_digest,
                ):
                    return denied
                parent = current
                allowed_actions = binding.get("runtime_allowed_actions")
        if parent is None:
            return denied if employee_bound else None
        metadata = parent.metadata
        if allowed_actions is None:
            if metadata.get("runtime_type") != "xiaox" or not metadata.get("runtime_gate_required"):
                return denied if employee_bound else None
            allowed_actions = metadata.get("runtime_allowed_actions")
        original = metadata.get("runtime_context") or {}
        if not employee_scope_matches(parent.status, context, original):
            return denied
        from app.application.employee_runtime.agent import restore_xiaox_employee_gate

        actions, gate = restore_xiaox_employee_gate(
            str(original.get("employee_id") or ""),
            original,
            input_data=metadata.get("_xiaox_input_data"),
        )
        if actions != allowed_actions:
            return denied
        verdict = gate(tool_id, action, dict(params))
        return None if isinstance(verdict, dict) and verdict.get("ok") is True else denied
    except RECOVERABLE_ERRORS:
        return denied


def _validate_local_mutation_input(
    tool_id: str, action: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    """Run owned, pure guards before creating a claim or invoking an adapter."""
    if (tool_id, action) == ("business_event", "shipment_create"):
        from app.domain.shipment.shipment_quantities import (
            ShipmentQuantityValidationError,
            validate_shipment_products,
        )

        items = params.get("items") or []
        if not items:
            return _tool_failure("PRODUCTS_REQUIRED", message="产品列表不能为空")
        try:
            validate_shipment_products(items)
        except ShipmentQuantityValidationError as exc:
            return exc.result()
    if (tool_id, action) == ("customers", "batch_delete"):
        from app.application.customer_deletion import valid_customer_delete_ids

        ids = params.get("ids") or params.get("customer_ids") or []
        if not valid_customer_delete_ids(ids):
            return service_failure(message="ids 须为非空正整数数组", deleted_count=0)
    return None


def _pre_dispatch_refusal(result: dict[str, Any]) -> dict[str, Any]:
    """Only host guards before claims/dispatch may attest this original no-effect result."""
    return {**result, "execution": {"outcome": "not_executed", "committed": False}}


def _confirmed_no_effect(step: AgentStep, output: dict, context: dict) -> dict | None:
    """Only host-authenticated receipts can confirm no effect on a failed write."""
    if step.tool_id == "desktop_automation":
        from app.application.agent_orchestrator.verification_surface import (
            attested_stale_desktop_result,
        )

        return attested_stale_desktop_result(step, output, dict(context or {}))
    from app.application.employee_runtime.agent import PackLookupFailure

    source = output.get("data")
    if (
        isinstance(source, PackLookupFailure)
        and source.get("employee_id") == output.get("employee_id")
        and source.get("execution") is output.get("execution")
        and execution_result_proven_not_executed(output)
    ):
        return output
    return None


class AgentToolExecutor:
    def execute_with_deadline(self, step, *, runtime_context, deadline_monotonic):
        from app.application.agent_orchestrator.tool_process import execute_isolated

        if str(step.tool_id).startswith("mcp__"):
            from app.application.tools.mcp.registry import browser_server_config

            config = browser_server_config(step.tool_id)
            if config is not None:
                from app.application.agent_orchestrator import browser_tool_process

                return browser_tool_process.execute_browser_isolated(
                    self, step, runtime_context, deadline_monotonic, config
                )
        if (step.tool_id, step.action) == ("dataset_rag", "rebuild_index") and step.params.get("background", True):
            from app.domain.app_pure.dataset_rag_queue import ensure_host_worker

            ensure_host_worker()
        return execute_isolated(self, step, runtime_context, deadline_monotonic)

    def execute(self, step: AgentStep, *, runtime_context: dict[str, Any]) -> dict[str, Any]:
        from app.utils.resilience.rate_limiter import (
            RateLimitBackendError,
            check_rate_limit,
            ensure_rate_limit_backend,
        )

        context_for_limit = runtime_context if isinstance(runtime_context, dict) else {}
        from app.domain.task_lifecycle.execution_mode import CONTEXT_KEY, deny_reason

        blocked = deny_reason(
            context_for_limit.get(CONTEXT_KEY),
            step.tool_id,
            step.action,
            dict(step.params or {}),
            lookup_spec=get_tool_action_spec,
        )
        if blocked:
            # Plan mode is enforced here, not by the model, so no other entry can bypass it.
            return _not_started("execution_mode_plan_blocked", blocked)
        window = tool_rate_window(context_for_limit, step.tool_id, step.action)
        try:
            ensure_rate_limit_backend()
            admission = check_rate_limit(*window)
        except RateLimitBackendError:
            return _guard_refusal(
                "tool_rate_limit_backend_unavailable", "工具限流服务暂不可用，本次操作未执行。", retryable=True
            )
        if not admission.get("allowed", True):
            return _guard_refusal(
                "tool_rate_limited",
                "该工具调用过于频繁，请稍后再试。",
                retryable=True,
                retry_after=max(1, int(admission.get("retry_after") or 60)),
            )
        from app.application.facades.tools_facade import execute_registered_workflow_tool

        params = dict(step.params or {})
        client_identity = not _QUERY_IDENTITY_FIELDS.isdisjoint(params)
        client_ids = "ids" in params
        if (interruption := executor_interruption(runtime_context or {}, time.monotonic, _UNKNOWN_MESSAGES)) is not None:
            return interruption
        spec = get_tool_action_spec(step.tool_id, step.action)
        context = dict(runtime_context or {})
        bind_tool_arguments(params, spec.input_schema if spec is not None else None, context)
        leftover = unresolved_placeholders(host_reference_params(step.tool_id, step.action, params)[0])
        if leftover:
            return _tool_failure(
                UNRESOLVED_CODE,
                message="参数包含未解析的占位符，已拒绝执行：" + "、".join(leftover)[:200],
                tool_id=step.tool_id,
                action=step.action,
            )
        validation = validate_tool_call(step.tool_id, step.action, params)
        if not validation.ok:
            return _pre_dispatch_refusal(executor_validation_failure(validation))
        if validation.normalized_params is not None:
            params = validation.normalized_params
        tool, spec = validation.tool_id, validation.spec
        authorized_spec = spec
        if (expected_schema := context.get("tool_schema_digest")) is not None:
            if "_actor_authorization" in context:
                from app.application.capability_catalog import authorized_tool_specs

                action_key = (tool, validation.action)
                authorized_spec = authorized_tool_specs(
                    context, include_aiopen=True, specs={action_key: spec} if spec is not None else {}
                ).get(action_key)
            if authorized_spec is None or expected_schema != authorized_spec.schema_digest:
                return _guard_refusal(
                    "schema_changed", "原调用发现的工具契约已变化，本次未执行，请重新读取契约。"
                )
            if spec is None or authorized_spec.input_schema != spec.input_schema:
                valid, message = validate_schema_object(authorized_spec.input_schema, params)
                if not valid:
                    return _pre_dispatch_refusal(
                        _tool_failure("schema_validation_failed", execution_status="not_started", message=message)
                    )
        if spec is not None and spec.availability == "aiopen":
            from app.application.aiopen.agent_bridge import supports_aiopen_step

            # Only the bound screen bridge exists in this worker. Other AIOPEN
            # catalog actions still require their separate authorized entry.
            if tool != "aiopen" or not supports_aiopen_step(validation.action):
                return _not_started("tool_entry_unsupported", "此工具需通过已授权的 AIOPEN 入口执行")
        guard_policy = str((runtime_context or {}).get("mutation_policy") or "")
        action = validation.action or step.action
        call_read_only = bool(spec and spec.is_read_only_call(params))
        blocked, guarded_batch = tool_write_policy(guard_policy, tool, action)
        if not call_read_only and blocked:
            return _tool_failure("mutation_blocked", message="当前轮次未授权该写入。")
        from app.application.agent_orchestrator import tool_permission as permits

        denied = permits.actor_tool_denial(
            tool, action, runtime_context, params, resolved_spec=authorized_spec or spec
        )
        if denied is not None:
            return denied
        denied = permits.approval_execution_denial(tool, action, runtime_context, managed_write=not call_read_only)
        if denied is not None:
            return denied
        from app.application.agent_orchestrator import verification_development as dev

        if (tool, validation.action) == ("employee", "execute") and dev.development_action(params)[1]:
            runtime_context, development_denied = dev.development_preflight(step, dict(runtime_context or {}))
            if development_denied is not None:
                return _pre_dispatch_refusal(development_denied)
        if (denied := _employee_runtime_gate_denial(tool, action, params, context)) is not None:
            return denied
        if (refusal := _validate_local_mutation_input(tool, action, params)) is not None:
            return _pre_dispatch_refusal(refusal)
        if tool == "catalog_products_v1":
            return _execute_catalog(step, params, dict(runtime_context or {}))
        reviewed_query, strip_hints, override = tool_query_route(
            tool, validation.action, params.get("entity") == "products", client_identity, client_ids
        )
        if override:
            return _query_failure("tool_identity_override")
        query_tenant = None
        if reviewed_query:
            query_tenant, denied = _reviewed_query_tenant(spec, params, dict(runtime_context or {}))
            if denied is not None:
                return denied
        from app.application.agent_orchestrator.business_write_guard import owns_elt_step

        runtime = params["_runtime_context"] = dict(runtime_context or {})
        if not owns_elt_step(runtime):
            runtime.pop("durable_elt_batch", None)
        if strip_hints:
            for hint in ("service_source", "route_module"):
                runtime.pop(hint, None)
        runtime_tenant_raw = runtime.get("tenant_id")
        runtime_tenant_id: int | None = query_tenant
        adapter = execution_tool_identity(step.tool_id, action, params)[0]
        if requires_sql_tenant(adapter, tool, action) and runtime_tenant_raw not in (None, ""):
            try:
                if isinstance(runtime_tenant_raw, bool) or not str(runtime_tenant_raw).isdigit():
                    raise ValueError
                if (runtime_tenant_id := int(runtime_tenant_raw)) <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return _tool_failure(
                    "invalid_tenant_context",
                    message="任务租户上下文无效，已拒绝执行工具",
                    tool_id=tool, action=action,
                )

        from app.application.agent_orchestrator.elt_checkpoint_recovery import (
            EltCheckpointWorkerExited,
        )
        from app.infrastructure.auth import agent_mod_scope
        from app.infrastructure.tenant_scope import owned_tenant_scope

        result: Any = None
        idem_key = ""
        try:
            # Restore authenticated SQL tenant scope outside HTTP; dataset tools
            # retain their opaque tenant keys without integer coercion.
            scope = owned_tenant_scope(runtime_tenant_id) if runtime_tenant_id is not None else nullcontext()
            inventory_query = (tool, action) == ("inventory", "query_transactions")
            with (
                without_request_active_mod() if inventory_query else nullcontext(),
                agent_mod_scope.agent_mod_execution_scope(runtime.get("_mod_authorization")),
                scope,
            ):
                if tool == "document_template":
                    from app.application.template_mutation_receipt import template_execution_denial

                    if (denied := template_execution_denial(step, runtime)) is not None:
                        return denied

                context_key = str(runtime.get("idempotency_key") or "").strip()
                client_key = str(params.get("idempotency_key") or "").strip()
                claim = tool_claim_route(
                    tool, action, bool(context_key or client_key), call_read_only,
                    bool(spec.idempotent) if spec is not None else None,
                )
                if claim == "reject":
                    return _guard_refusal(
                        "task_identity_required", "写操作缺少稳定的业务调用标识，本次未执行。"
                    )
                if claim != "skip":
                    idem_key, replay = permits.begin_idempotent_replay(
                        runtime, tool, action, params,
                        validated_read_only=call_read_only if spec is not None else None,
                    )
                    if replay is not None:
                        return replay
                receipt_scope: AbstractContextManager[Any] = nullcontext()
                if idem_key and claim == "customer":
                    from app.application.customer_creation_receipt import customer_creation_claim

                    receipt_scope = customer_creation_claim(
                        idem_key, permits._fingerprint(params), str(runtime_tenant_id or "")
                    )
                elif idem_key and claim == "template":
                    from app.application.template_mutation_receipt import template_mutation_claim

                    receipt_scope = template_mutation_claim(
                        idem_key, permits._fingerprint(params), runtime, action
                    )
                try:
                    from app.application.tools.surface_authority import surface_invocation_scope
                    from app.infrastructure.llm.model_admission import model_rate_limit_scope

                    with (
                        receipt_scope,
                        model_rate_limit_scope(runtime),
                        surface_invocation_scope(
                            tool, action, {k: v for k, v in params.items() if k != "_runtime_context"},
                            runtime,
                        ),
                    ):
                        route, opens_effect = tool_dispatch_route(
                            step.tool_id, reviewed_query, call_read_only,
                            guarded_batch and runtime.get("mutation_policy") == "allow_once",
                        )
                        if route == "guarded":
                            from app.application.workflow.guarded_batch_delete import (
                                execute_guarded_batch_delete,
                            )

                            scopes = runtime.get("_bulk_preview_scopes")
                            digest = scopes.get(tool) if isinstance(scopes, dict) else None
                            if not isinstance(digest, str) or not digest:
                                return _tool_failure("preview_required", message="删除范围未确认，请重新预览。")
                            runtime["_bulk_preview_scope"] = {"tool": tool, "digest": digest}
                        if opens_effect:
                            from app.application.agent_orchestrator import task_dispatcher

                            # Idempotency does not prove another worker can see a local receipt.
                            task_dispatcher.note_open_effect(str(context.get("run_id") or ""), step.step_id)
                        if route == "guarded":
                            result = execute_guarded_batch_delete(
                                tool_id=tool, action=action, params=params
                            )
                        elif route == "reviewed":
                            result = _dispatch_reviewed_query(step.tool_id, action, params)
                        else:
                            options = {"managed_mod_write": True} if route == "mod_write" else {}
                            result = execute_registered_workflow_tool(
                                step.tool_id, action, params, **options
                            )
                except (WorkerLeaseLost, EltCheckpointWorkerExited, TimeoutError):
                    raise
                except BOUNDARY_ERRORS as exc:
                    failure = failure_details(
                        exc, read_only=call_read_only, uncertain=invocation_requires_reconciliation()
                    )
                    category = operational_failure_category(exc) if isinstance(exc, RECOVERABLE_ERRORS) else None
                    result = executor_failure(failure, type(exc).__name__, category)
                    if category is not None and result["retryable"]:
                        from app.utils.resilience.retry import retry_after_seconds

                        headers = getattr(getattr(exc, "response", None), "headers", {})
                        if (delay := retry_after_seconds(headers.get("retry-after"))) is not None:
                            result["retry_after_seconds"] = delay
                    if category is None or isinstance(exc, PermissionError):
                        if idem_key:
                            permits.finish_idempotent_replay(idem_key, result)
                        raise
                finally:
                    if idem_key and not isinstance(result, dict):
                        permits.finish_idempotent_replay(
                            idem_key,
                            {**_UNKNOWN, "error_code": "tool_execution_interrupted"},
                        )
        except agent_mod_scope.AgentModAuthorizationError as exc:
            return _tool_failure("mod_authorization_invalid", message=str(exc), tool_id=tool, action=action)
        if call_read_only:
            from app.domain.task_lifecycle.runtime_read_failures import read_execution_envelope

            result = read_execution_envelope(result)
        output = executor_output(
            result, tool, action, call_read_only, StepOutputs, _UNKNOWN,
            (recovery_decision, validate_tool_result, invocation_requires_reconciliation),
        )

        if not isinstance(result, dict):
            return output  # The finally block already fenced the interrupted claim.
        # Verify host admissions before settling the original durable claim.
        result = normalize_tool_execution_result(step, output, dict(runtime_context or {}))
        result = executor_settlement(
            step, action, result, call_read_only, StepOutputs, _UNKNOWN,
            (invocation_requires_reconciliation, _confirmed_no_effect, runtime_context),
        )
        if "recovery_action" in result:
            result.update(recovery_decision(result))
        if idem_key:
            permits.finish_idempotent_replay(idem_key, result)
        return cast("dict[str, Any]", result)


def _expired_deadline() -> dict[str, Any]:
    return {**_NOT_STARTED, "error_code": "tool_deadline_expired", "outcome": "not_started"}


def execute_with_tool_deadline(
    executor: Any, step: AgentStep, *, runtime_context: dict[str, Any], timeout_seconds: float
) -> dict[str, Any]:
    """Propagate deadlines; workers restore scopes, strict custom adapters must be bounded."""
    timeout = float(timeout_seconds)
    if not math.isfinite(timeout) or timeout <= 0:
        return _tool_failure("invalid_tool_timeout", retryable=False)
    from app.application.tool_execution_deadline import remaining_invocation_seconds

    started = time.monotonic()
    bounds = executor_deadline(
        started, timeout, remaining_invocation_seconds(math.inf), step.repair_history, lambda: time.time()
    )
    if bounds is None:
        return _tool_failure("invalid_tool_retry_deadline", retryable=False)
    deadline, ceiling = bounds
    if deadline <= started:
        return _expired_deadline()
    timeout = deadline - started
    from app.domain.task_lifecycle.tool_timeouts import uses_elt_file_deadlines

    file_deadlines = isinstance(executor, AgentToolExecutor) and uses_elt_file_deadlines(
        step.tool_id, step.action, step.params or {}
    )
    invocation_limit = ceiling if file_deadlines else deadline
    context = dict(
        runtime_context,
        timeout_seconds=timeout,
        deadline_monotonic=deadline,
        deadline_utc=(datetime.now(UTC) + timedelta(seconds=timeout)).isoformat(),
    )
    bounded = getattr(executor, "execute_with_deadline", None)
    if env_flag("XCAGI_AGENT_TOOL_HARD_TIMEOUT_REQUIRED") and not callable(bounded):
        return _tool_failure(
            "tool_deadline_unsupported",
            retryable=False,
            message="工具缺少可取消/隔离的有界执行适配器，已拒绝执行",
        )
    result: Any = None
    from app.application.agent_orchestrator.elt_checkpoint_recovery import EltCheckpointWorkerExited
    from app.infrastructure.auth import agent_mod_scope

    completed_in_time = dispatched = returned = False
    invocation = None
    from app.utils.resilience.rate_limiter import (
        ToolCircuitOpenError,
        ToolConcurrencyLimitError,
        tool_execution_slot,
    )

    # Refuse an already revoked host binding before opening a write effect,
    # reserving an execution slot, or spawning a worker. The child rechecks;
    # a later refusal cannot erase an effect opened by this attempt.
    try:
        with agent_mod_scope.agent_mod_execution_scope(context.get("_mod_authorization")):
            pass
    except agent_mod_scope.AgentModAuthorizationError as exc:
        return _not_started(
            "mod_authorization_invalid", str(exc), tool_id=step.tool_id, action=step.action
        )

    try:
        tenant_id = (
            runtime_context.get("tenant_id")
            or runtime_context.get("local_user_id")
            or runtime_context.get("actor_id")
            or "shared"
        )
        with tool_execution_slot(f"{step.tool_id}.{step.action}", tenant_id=str(tenant_id)) as record_result:
            with invocation_deadline(invocation_limit) as invocation:
                if time.monotonic() >= deadline:
                    return _expired_deadline()
                spec = get_tool_action_spec(step.tool_id, step.action)
                if not step.idempotent or (
                    type(executor) is not AgentToolExecutor
                    and (spec is None or not spec.is_read_only_call(step.params or {}))
                ):
                    from app.application.agent_orchestrator.task_dispatcher import note_open_effect

                    note_open_effect(str(context.get("run_id") or ""), step.step_id)
                dispatched = True
                result = (
                    bounded(step, runtime_context=context, deadline_monotonic=deadline)
                    if callable(bounded)
                    else executor.execute(step, runtime_context=context)
                )
                completed_in_time = time.monotonic() <= invocation_limit
            # Keep the original receipt for timeout and uncertain-I/O evidence.
            normalized = normalize_tool_execution_result(step, result, context) if isinstance(result, dict) else result
            record_result(normalized)
    except TimeoutError as exc:
        if not dispatched:
            return _tool_failure(
                "tool_admission_timeout", **failure_details(exc, read_only=False, dispatched=False)
            )
    except ToolConcurrencyLimitError:
        return _not_started(
            "tool_concurrency_limited",
            "工具并发已达上限，本次操作尚未开始，请稍后重试。",
            retryable=True,
        )
    except ToolCircuitOpenError as exc:
        return _not_started(
            "tool_circuit_open",
            "该工具暂时不可用，本次操作尚未开始，请稍后重试。",
            retryable=True,
            retry_after=exc.retry_after,
        )
    except (WorkerLeaseLost, EltCheckpointWorkerExited):
        raise
    except BOUNDARY_ERRORS as exc:
        if not dispatched:
            return executor_failure(failure_details(exc, read_only=False, dispatched=False), type(exc).__name__)
        if invocation is None or not invocation.uncertain:
            raise
        completed_in_time = file_deadlines or time.monotonic() <= deadline
        result = {"error_code": "tool_exception_after_unknown_io", "exception_type": type(exc).__name__}
    else:
        returned = True
    uncertain_io = list(invocation.uncertain) if invocation is not None else []
    refusal = executor_receipt(
        result, uncertain_io, completed_in_time, returned, StepOutputs, _UNKNOWN, _UNKNOWN_MESSAGES
    )
    if refusal is not None:
        return refusal
    # Ordinary receipts are already normalized. Recheck live host admissions.
    identity = step.tool_id, step.action
    if identity in {("employee", "execute"), ("enterprise_cognition", "plan")} or plan_admission_receipt(result):
        normalized = normalize_tool_execution_result(step, result, context)
    if identity == ("business_db", "write") and normalized.get("success") is True:
        if isinstance(step.params.get("payload"), dict):
            from app.domain.shared_services.tools_workflow_common import (
                _remember_business_db_target,
            )

            _remember_business_db_target(
                context,
                str(step.params.get("entity") or ""),
                str(step.params.get("operation") or "create"),
                normalized,
            )
    return normalized
