from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import text as text
from sqlalchemy.exc import SQLAlchemyError

from app.application.workflow.approval_persistence_writes import (
    mark_durable_outcome as mark_durable_outcome,
)
from app.application.workflow.approval_persistence_writes import (
    persist_workflow_approval as persist_workflow_approval,
)
from app.application.workflow.workflow_types import (
    ApprovalRequest,
    PlanGraph,
    plan_fingerprint,
    plan_from_dict,
    plan_to_dict,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

_APPROVAL_STORAGE_ERRORS: tuple[type[Exception], ...] = RECOVERABLE_ERRORS + (SQLAlchemyError,)

# 可靠工作流快照在 ``business_data`` 中的键：用于在进程重启后重建/续跑获批计划。
# 仅凭 DB 的 request/status/text 不足以证明存在可执行工作流，必须依赖本快照。
SNAPSHOT_KEY = "durable_workflow_snapshot"
SNAPSHOT_VERSION = 2


def _plan_digest(plan: PlanGraph | None) -> str:
    """Bind an approval to the exact reviewed plan, including every step and edge."""
    if plan is None:
        return ""
    return plan_fingerprint(plan)


def _contract_digest(plan: PlanGraph | None) -> str:
    """Fingerprint the current server-owned contracts for every graph action."""
    if plan is None:
        return ""
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    contracts: list[dict[str, Any]] = []
    for node in plan.nodes:
        if node.tool_id == "clarify":
            continue
        if (node.tool_id, node.action) == ("data_docking", "auto_ingest"):
            contracts.append(
                {
                    "node_id": node.node_id,
                    "tool_id": node.tool_id,
                    "action": node.action,
                    "contract": {"version": "docking-approval-v1", "risk": "high"},
                }
            )
            continue
        spec = get_tool_action_spec(node.tool_id, node.action)
        if spec is None:
            return ""
        contracts.append(
            {
                "node_id": node.node_id,
                "tool_id": node.tool_id,
                "action": node.action,
                "contract": {
                    "version": str(spec.version or ""),
                    "risk": str(spec.risk or "high"),
                    "permission": str(spec.permission or ""),
                    "input_schema": spec.input_schema,
                    "required_params": sorted(str(key) for key in spec.required_params or []),
                    "idempotent": spec.idempotent is True,
                    "read_only": spec.read_only is True,
                    "cost_units": int(spec.cost_units or 0),
                    "timeout_seconds": int(spec.timeout_seconds or 0),
                    "retry": spec.retry,
                    "availability": str(spec.availability or ""),
                    "owner_mod_id": str(spec.owner_mod_id or ""),
                },
            }
        )
    encoded = json.dumps(contracts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# 可靠 AI 工作流执行结束后的终态（原子真值，杜绝重放且失败如实）。
# 复用既有 ApprovalStatus，绝不新增状态字符串：
# - 成功执行 → ``approved``（正常获批终态，工作台过滤器可见）。
# - 执行失败 → ``cancelled``（既有取消态）。
# 两者都是终态，不被任何加载器接受（预审批仅 pending、执行恢复仅 approved），
# 因此重复审批无法重新进入、无法重放业务。
# ``workflow_execution`` 业务数据中的有界安全代码（绝不落原始异常正文）。
WORKFLOW_EXECUTION_SUCCESS_CODE = "workflow_execution_success"
WORKFLOW_EXECUTION_FAILED_CODE = "workflow_execution_failed"
AGENT_RUN_UNAVAILABLE_CODE = "agent_run_unavailable"
WORKFLOW_SNAPSHOT_UNAVAILABLE_CODE = "workflow_snapshot_unavailable"
WORKFLOW_PLAN_UNAVAILABLE_CODE = "workflow_plan_unavailable"
# 销售闭环因「没有仓库 / 没有库存」失败：用户可以自己补齐，给出固定的操作引导。
WAREHOUSE_NOT_INITIALIZED_CODE = "warehouse_not_initialized"
INVENTORY_NOT_READY_CODE = "inventory_not_ready"
SETUP_GUIDANCE_CODES = frozenset({WAREHOUSE_NOT_INITIALIZED_CODE, INVENTORY_NOT_READY_CODE})

_SAFE_OUTCOME_MESSAGES = {
    WORKFLOW_EXECUTION_SUCCESS_CODE: "AI 工作流执行完成",
    WORKFLOW_EXECUTION_FAILED_CODE: "AI 工作流执行失败",
    AGENT_RUN_UNAVAILABLE_CODE: "Agent Run 不可用",
    WORKFLOW_SNAPSHOT_UNAVAILABLE_CODE: "持久化工作流快照不可用",
    WORKFLOW_PLAN_UNAVAILABLE_CODE: "工作流计划不可用",
    WAREHOUSE_NOT_INITIALIZED_CODE: (
        "当前企业还没有可用仓库：请先在「库存管理」点击「初始化默认仓库」，为产品入库后再重新提交"
    ),
    INVENTORY_NOT_READY_CODE: (
        "仓库中这个产品没有足够的可用库存：请先在「库存管理 → 入库」登记库存后再重新提交"
    ),
}


def canonical_workflow_outcome(*, success: bool, code: str = "") -> tuple[str, str]:
    """返回固定的安全结果码/消息，不处理或转发任何底层文本。"""
    if success:
        safe_code = WORKFLOW_EXECUTION_SUCCESS_CODE
    else:
        requested = str(code or "").strip()
        safe_code = (
            requested
            if requested
            in {
                WORKFLOW_EXECUTION_FAILED_CODE,
                AGENT_RUN_UNAVAILABLE_CODE,
                WORKFLOW_SNAPSHOT_UNAVAILABLE_CODE,
                WORKFLOW_PLAN_UNAVAILABLE_CODE,
                WAREHOUSE_NOT_INITIALIZED_CODE,
                INVENTORY_NOT_READY_CODE,
            }
            else WORKFLOW_EXECUTION_FAILED_CODE
        )
    return safe_code, _SAFE_OUTCOME_MESSAGES[safe_code]


def closed_loop_setup_failure_code(agent_run: Any) -> str | None:
    """从失败的 Agent Run 中识别「仓库未初始化 / 库存未入库」两类可自助修复的闭环失败。

    只比对结构化字段（``error_code`` + ``failed_step``），返回固定安全码，
    不转发任何底层文本。
    """
    for step in list(getattr(agent_run, "steps", []) or []):
        candidates = [getattr(step, "output", None)]
        candidates.extend(list(getattr(step, "observations", []) or []))
        for out in candidates:
            if not isinstance(out, dict):
                continue
            nested = out.get("result") if isinstance(out.get("result"), dict) else None
            for row in (out, nested):
                if not isinstance(row, dict):
                    continue
                if row.get("error_code") != "CLOSED_LOOP_EXECUTION_FAILED":
                    continue
                failed_step = str(row.get("failed_step") or "")
                message = str(row.get("message") or "")
                if failed_step == "resolve_warehouse" and message.startswith(
                    "当前租户下无可用仓库"
                ):
                    return WAREHOUSE_NOT_INITIALIZED_CODE
                if failed_step == "resolve_inventory" and message.startswith(
                    "可交付库存台账匹配数为 0"
                ):
                    return INVENTORY_NOT_READY_CODE
    return None


def freeze_approval_plan(plan: PlanGraph | None, node_id: str) -> PlanGraph | None:
    """Copy the same explicit policy elevations persisted in the original run."""
    # Only approval_required_node_ids elevate a node to high in AgentOrchestrator.
    # A medium-risk step can also await review under the normal risk policy. Its
    # snapshot must retain that original risk, or the workspace rejects the
    # unchanged run on fingerprint comparison before any approved effect.
    snapshot_plan = plan_from_dict(plan)
    if snapshot_plan is not None:
        metadata = snapshot_plan.metadata if isinstance(snapshot_plan.metadata, dict) else {}
        required = {
            str(value) for value in metadata.get("approval_required_node_ids", []) if str(value)
        }
        for item in snapshot_plan.nodes:
            if item.node_id in required:
                item.risk = "high"
    return snapshot_plan


def _build_workflow_snapshot(
    request: ApprovalRequest,
    runtime_context: dict[str, Any] | None,
    plan: PlanGraph | None,
) -> dict[str, Any]:
    """构造绑定当前租户的完整工作流快照。"""
    from app.infrastructure.tenant_scope import current_tenant_id

    snapshot_plan = freeze_approval_plan(plan, request.node_id)
    persisted_plan_id = str(getattr(snapshot_plan, "plan_id", "") or request.plan_id)
    return {
        "version": SNAPSHOT_VERSION,
        "plan_id": persisted_plan_id,
        "tenant_id": current_tenant_id(),
        "node": {
            "node_id": request.node_id,
            "tool_id": request.tool_id,
            "action": request.action,
            "params": dict(request.params or {}),
        },
        "plan": plan_to_dict(snapshot_plan) if snapshot_plan is not None else None,
        "plan_sha256": _plan_digest(snapshot_plan),
        "contract_sha256": _contract_digest(snapshot_plan),
        "runtime_context": dict(runtime_context or {}),
        "agent_run_id": "",
        "approved_step_id": "",
        "observed_run_id": "",
    }


def _is_valid_plan_for_snapshot(plan: PlanGraph | None) -> bool:
    """仅对节点完整的计划持久化可恢复快照。"""
    if plan is None:
        return False
    if not str(plan.plan_id or "").strip() or not plan.nodes:
        return False
    return all(
        str(n.node_id or "") and str(n.tool_id or "") and str(n.action or "") for n in plan.nodes
    )


def _resolve_applicant(db, runtime_context: dict[str, Any] | None):
    from app.db.models.user import User

    context = runtime_context or {}
    raw = next(
        (
            context.get(key)
            for key in ("local_user_id", "actor_id", "user_id")
            if context.get(key) not in (None, "")
        ),
        None,
    )
    if raw is None:
        return None
    text_value = str(raw).strip()
    if text_value.isdigit():
        return db.query(User).filter(User.id == int(text_value), User.is_active == True).first()

    user = db.query(User).filter(User.username == text_value, User.is_active == True).first()
    if user is not None:
        return user
    matches = (
        db.query(User)
        .filter(
            (User.email == text_value) | (User.display_name == text_value),
            User.is_active == True,
        )
        .limit(2)
        .all()
    )
    return matches[0] if len(matches) == 1 else None


def persist_agent_run_link(
    request_id: str,
    *,
    agent_run_id: str,
    approved_step_id: str,
) -> bool:
    try:
        from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
        from app.db.session import get_db

        with get_db() as db:
            persisted = (
                db.query(ApprovalRequestModel)
                .filter(ApprovalRequestModel.request_no == request_id)
                .first()
            )
            if (
                persisted is None
                or not str(agent_run_id).strip()
                or not str(approved_step_id).strip()
            ):
                return False
            if _validated_snapshot(persisted) is None:
                return False
            previous_data = persisted.business_data
            business_data = json.loads(persisted.business_data) if persisted.business_data else {}
            prior_run = str(business_data.get("agent_run_id") or "").strip()
            prior_step = str(business_data.get("approved_step_id") or "").strip()
            if str(persisted.status) != "pending" or (
                (prior_run or prior_step)
                and (
                    prior_run != str(agent_run_id).strip()
                    or prior_step != str(approved_step_id).strip()
                )
            ):
                return False
            business_data["agent_run_id"] = str(agent_run_id or "").strip()
            business_data["approved_step_id"] = str(approved_step_id or "").strip()
            snapshot = business_data.get(SNAPSHOT_KEY)
            if not isinstance(snapshot, dict):
                return False
            if isinstance(snapshot, dict):
                snapshot["agent_run_id"] = str(agent_run_id or "").strip()
                snapshot["approved_step_id"] = str(approved_step_id or "").strip()
            business_data[SNAPSHOT_KEY] = snapshot
            changed = (
                db.query(ApprovalRequestModel)
                .filter(
                    ApprovalRequestModel.id == persisted.id,
                    ApprovalRequestModel.status == "pending",
                    ApprovalRequestModel.business_data == previous_data,
                )
                .update(
                    {"business_data": json.dumps(business_data, ensure_ascii=False, default=str)},
                    synchronize_session=False,
                )
            )
            return bool(changed == 1)
    except _APPROVAL_STORAGE_ERRORS as exc:
        logger.warning("AI 审批关联 Agent Run 持久化失败 type=%s", type(exc).__name__)
        return False


def persist_observed_run_link(request_id: str, *, observed_run_id: str) -> None:
    """Link the chat trace that is waiting. This is not the run resume will execute."""
    try:
        from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
        from app.db.session import get_db

        with get_db() as db:
            persisted = (
                db.query(ApprovalRequestModel)
                .filter(ApprovalRequestModel.request_no == request_id)
                .first()
            )
            if persisted is None:
                return
            business_data = json.loads(persisted.business_data) if persisted.business_data else {}
            snapshot = business_data.get(SNAPSHOT_KEY)
            if isinstance(snapshot, dict):
                snapshot["observed_run_id"] = str(observed_run_id or "").strip()
                business_data[SNAPSHOT_KEY] = snapshot
                persisted.business_data = json.dumps(business_data, ensure_ascii=False, default=str)
                db.commit()
    except _APPROVAL_STORAGE_ERRORS as exc:
        logger.warning("AI 审批关联观察任务持久化失败 type=%s", type(exc).__name__)


def _safe_plan_from_snapshot(plan_data: Any) -> PlanGraph | None:
    """从快照精确还原 ``PlanGraph``；结构不合法返回 ``None``（fail-closed）。"""
    if not isinstance(plan_data, dict):
        return None
    nodes = plan_data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return None
    if not str(plan_data.get("plan_id") or ""):
        return None
    try:
        plan = plan_from_dict(plan_data)
    except (TypeError, ValueError, KeyError, AttributeError):
        return None
    if plan is None or not plan.nodes:
        return None
    return plan


def _validated_snapshot(persisted) -> dict[str, Any] | None:
    """对已加载的审批请求做快照结构/匹配/租户校验，返回可执行快照或 ``None``（fail-closed）。

    校验：非 ``workflow_tool`` / 快照缺失 / 畸形 / 版本不符 / 计划不完整 / 计划无匹配节点
    / 租户错配 / 跨请求替换 → ``None``。调用方负责状态与重放守卫。
    """
    from app.infrastructure.tenant_scope import current_tenant_id

    if str(persisted.business_type or "").strip() != "workflow_tool":
        return None
    try:
        business_data = json.loads(persisted.business_data) if persisted.business_data else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(business_data, dict):
        return None
    snapshot = business_data.get(SNAPSHOT_KEY)
    if not isinstance(snapshot, dict):
        return None
    if snapshot.get("version") != SNAPSHOT_VERSION:
        return None
    plan_id = str(snapshot.get("plan_id") or "")
    if not plan_id:
        return None
    node = snapshot.get("node")
    if (
        not isinstance(node, dict)
        or not str(node.get("node_id") or "")
        or not str(node.get("tool_id") or "")
        or not str(node.get("action") or "")
    ):
        return None
    node_id = str(node.get("node_id") or "")
    node_tool = str(node.get("tool_id") or "")
    node_action = str(node.get("action") or "")
    # 跨请求替换守卫：快照的 plan_id/node_id/tool_id/action/params 必须与
    # 请求编码的 business_data 顶层精确一致；快照与请求 params 都必须是真实 dict。
    biz_params = business_data.get("params")
    if not isinstance(biz_params, dict):
        return None
    node_params = node.get("params")
    if not isinstance(node_params, dict):
        return None
    if (
        str(business_data.get("plan_id") or "") != plan_id
        or str(business_data.get("node_id") or "") != node_id
        or str(business_data.get("tool_id") or "") != node_tool
        or str(business_data.get("action") or "") != node_action
        or biz_params != node_params
    ):
        return None
    plan = _safe_plan_from_snapshot(snapshot.get("plan"))
    if plan is None:
        return None
    # Approval is valid only for the complete graph that was presented for review.
    # This covers downstream nodes/edges as well as the individually approved node.
    if snapshot.get("plan_sha256") != _plan_digest(plan):
        return None
    contract_digest = _contract_digest(plan)
    if not contract_digest or snapshot.get("contract_sha256") != contract_digest:
        return None
    restored_plan_id = str(getattr(plan, "plan_id", "") or "")
    # 新快照必须精确一致。兼容早期 AgentRun 已持久化的单节点恢复计划：它会把
    # 父计划 ``plan_id`` 确定性地派生为 ``{plan_id}:{node_id}``。仅允许这个精确
    # 后缀且计划必须只有一个匹配节点；其它任何 plan_id 差异仍 fail-closed。
    legacy_single_node_plan_id = len(plan.nodes) == 1 and restored_plan_id == f"{plan_id}:{node_id}"
    if restored_plan_id != plan_id and not legacy_single_node_plan_id:
        return None
    # 计划必须包含与快照节点精确匹配的节点（node_id + tool_id + action + params）。
    plan_node = next((n for n in plan.nodes if n.node_id == node_id), None)
    if plan_node is None:
        return None
    plan_node_params = plan_node.params
    if not isinstance(plan_node_params, dict):
        return None
    if (
        plan_node.tool_id != node_tool
        or plan_node.action != node_action
        or plan_node_params != node_params
    ):
        return None
    # 租户绑定守卫：快照必须记录有效整数租户，且当前租户必须存在并与之相等；
    # 任一缺失/非法/不匹配一律 fail-closed（绝不放行 tenant_id=null 或无租户快照）。
    try:
        snapshot_tenant_int = int(snapshot.get("tenant_id") or 0)
    except (TypeError, ValueError):
        return None
    current = current_tenant_id()
    if current is None:
        return None
    try:
        current_int = int(current)
    except (TypeError, ValueError):
        return None
    if current_int != snapshot_tenant_int:
        return None
    runtime_context = snapshot.get("runtime_context")
    if not isinstance(runtime_context, dict):
        runtime_context = {}
    return {
        "plan": plan,
        "runtime_context": runtime_context,
        "plan_id": plan_id,
        "agent_run_id": str(snapshot.get("agent_run_id") or "").strip(),
        "approved_step_id": str(snapshot.get("approved_step_id") or "").strip(),
        "observed_run_id": str(snapshot.get("observed_run_id") or "").strip(),
    }


def load_durable_workflow_snapshot(
    request_id: str,
    *,
    allow_terminal: bool = False,
    raise_storage_errors: bool = False,
) -> dict[str, Any] | None:
    """严格加载绑定 ``request_no`` 的可靠工作流快照（fail-closed）。

    校验快照、租户和状态；存在执行结果时拒绝加载。批量写入还须取得持久执行声明。
    """
    from app.db.models.approval import (
        ApprovalRequest as ApprovalRequestModel,
    )
    from app.db.session import get_db

    try:
        with get_db() as db:
            persisted = (
                db.query(ApprovalRequestModel)
                .filter(ApprovalRequestModel.request_no == request_id)
                .first()
            )
            if persisted is None:
                return None
            status = str(persisted.status or "").strip()
            # 精确状态守卫：预审批仅 pending；执行恢复仅 approved。
            required = "approved" if allow_terminal else "pending"
            if status != required:
                return None
            try:
                business_data = (
                    json.loads(persisted.business_data) if persisted.business_data else {}
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if not isinstance(business_data, dict):
                return None
            # 重放守卫：一旦写入 ``workflow_execution``，说明该请求的工作流已被执行过
            # （无论成/败）并落为终态；后续任何恢复调用都必须拒绝，杜绝重复审批重放业务。
            if "workflow_execution" in business_data:
                return None
            return _validated_snapshot(persisted)
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("load durable workflow snapshot failed")
        if raise_storage_errors:
            raise
        return None


def load_legacy_capability_run(
    request_id: str,
    *,
    read_run: Callable[[str], Any],
    user_id: str,
    runtime_context: dict[str, Any],
    tool_id: str,
    action: str,
    params: dict[str, Any],
) -> tuple[bool, Any | None]:
    """Fence old approvals before publishing a new task; uncertain bindings cannot replay."""
    from app.application.agent_orchestrator.unified_task import _assert_reused_run_scope
    from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
    from app.db.session import get_db

    try:
        with get_db() as db:
            row = db.query(ApprovalRequestModel).filter_by(request_no=request_id).first()
            if row is None:
                return False, None
            snapshot = _validated_snapshot(row)
            if not snapshot or str(row.applicant_id) != user_id:
                return True, None
            run = read_run(snapshot["agent_run_id"])
            if run is None:
                return True, None
            for context in (runtime_context, snapshot["runtime_context"]):
                _assert_reused_run_scope(
                    run, user_id=user_id, tenant_id=str(row.tenant_id), runtime_context=context
                )
            original_context = run.metadata.get("runtime_context") or {}
            contexts = (runtime_context, original_context, snapshot["runtime_context"])
            identities = {
                (
                    str(context.get("conversation_id") or context.get("session_id") or ""),
                    str(context.get("call_id") or ""),
                    str(context.get("idempotency_key") or context.get("turn_id") or ""),
                )
                for context in contexts
            }
            plan = plan_from_dict(run.metadata.get("plan"))
            step = next(
                (item for item in run.steps if item.node_id == snapshot["approved_step_id"]), None
            )
            data = json.loads(row.business_data or "{}")
            if (
                len(identities) != 1
                or not all(next(iter(identities)))
                or any(
                    str(context.get("tenant_id") or "") != str(row.tenant_id)
                    for context in contexts
                )
                or plan is None
                or run.plan_id != snapshot["plan"].plan_id
                or str(run.metadata.get("approval_request_id") or request_id) != request_id
                or _plan_digest(plan) != _plan_digest(snapshot["plan"])
                or data.get("agent_run_id") != run.run_id
                or data.get("approved_step_id") != snapshot["approved_step_id"]
                or data.get("node_id") != snapshot["approved_step_id"]
                or step is None
                or (step.tool_id, step.action, step.params) != (tool_id, action, params)
            ):
                return True, None
            return True, run
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("read legacy capability approval failed request_no=%s", request_id)
        return True, None


def find_pending_approval_for_run(
    run: Any, *, approved_step_id: str, request_ids: tuple[str, ...] = ()
) -> str:
    """Read a pending approval bound to this exact run; never create or rebind one."""
    from sqlalchemy import or_

    from app.application.agent_orchestrator.unified_task import _assert_reused_run_scope
    from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
    from app.db.session import get_db
    from app.infrastructure.tenant_scope import current_tenant_id

    try:
        context = run.metadata.get("runtime_context") or {}
        plan = plan_from_dict(run.metadata.get("plan"))
        tenant = current_tenant_id()
        if (
            not tenant
            or str(context.get("tenant_id") or "") != str(tenant)
            or plan is None
            or plan.plan_id != run.plan_id
        ):
            return ""
        bound_id = str(run.metadata.get("approval_request_id") or "").strip()
        candidates = [value for value in request_ids if value]
        with get_db() as db:
            rows = (
                db.query(ApprovalRequestModel)
                .filter(
                    ApprovalRequestModel.tenant_id == tenant,
                    ApprovalRequestModel.applicant_id == int(run.user_id),
                    ApprovalRequestModel.status == "pending",
                    ApprovalRequestModel.business_type == "workflow_tool",
                    (
                        ApprovalRequestModel.request_no == bound_id
                        if bound_id
                        else or_(
                            ApprovalRequestModel.request_no.in_(candidates),
                            ApprovalRequestModel.business_data.contains(
                                run.run_id, autoescape=True
                            ),
                        )
                    ),
                )
                .all()
            )
            matches = []
            for row in rows:
                data = json.loads(row.business_data or "{}")
                snapshot = _validated_snapshot(row)
                if (
                    not isinstance(data, dict)
                    or "workflow_execution" in data
                    or not snapshot
                    or snapshot["agent_run_id"] != run.run_id
                    or snapshot["approved_step_id"] != approved_step_id
                    or _plan_digest(snapshot["plan"]) != _plan_digest(plan)
                ):
                    continue
                saved_context = snapshot["runtime_context"]
                _assert_reused_run_scope(
                    run,
                    user_id=str(row.applicant_id),
                    tenant_id=str(row.tenant_id),
                    runtime_context=saved_context,
                )
                if any(
                    str(saved_context.get(key) or "") != str(context.get(key) or "")
                    for key in ("tenant_id", "session_id", "conversation_id")
                ):
                    continue
                matches.append(str(row.request_no))
            return matches[0] if len(matches) == 1 else ""
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("read bound pending approval failed run_id=%s", run.run_id)
        return ""


def load_workflow_snapshot_for_execution(request_id: str) -> dict[str, Any] | None:
    """获批后恢复执行专用的严格加载器（fail-closed，绝不重放）。

    状态守卫：接受审批中的请求，或已获批且带有精确 AgentRun 领取记录的请求。
    取消、失败和已记录执行结果的请求一律拒绝。
    重放守卫：一旦写入 ``workflow_execution``（无论成/败）即已执行过，一律拒绝。
    """
    from app.db.models.approval import (
        ApprovalRequest as ApprovalRequestModel,
    )
    from app.db.session import get_db

    try:
        with get_db() as db:
            persisted = (
                db.query(ApprovalRequestModel)
                .filter(ApprovalRequestModel.request_no == request_id)
                .first()
            )
            if persisted is None:
                return None
            status = str(persisted.status or "").strip()
            if status not in ("pending", "in_progress", "approved"):
                return None
            try:
                business_data = (
                    json.loads(persisted.business_data) if persisted.business_data else {}
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if not isinstance(business_data, dict):
                return None
            # 重放守卫：已经执行过（workflow_execution 已落）→ 拒绝再现，杜绝重放。
            if "workflow_execution" in business_data:
                return None
            snapshot = _validated_snapshot(persisted)
            if status == "approved":
                claim = business_data.get("agent_execution_claim")
                if (
                    not isinstance(claim, dict)
                    or not snapshot
                    or (
                        claim.get("agent_run_id") != snapshot.get("agent_run_id")
                        or claim.get("approved_step_id") != snapshot.get("approved_step_id")
                    )
                ):
                    return None
            return snapshot
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("load workflow snapshot for execution failed request_no=%s", request_id)
        return None


def mark_durable_request_approved_and_load(request_id: str) -> dict[str, Any] | None:
    """直接恢复路径：把仍为 ``pending`` 的可靠请求过渡到获批态并加载可执行快照。

    - 仅接受精确 ``pending``（预审批可用态）；已完成/失败/拒绝/取消/撤回等任意终态
      一律 fail-closed（拒绝重复审批重新进入）。
    - 快照绑定校验与预审批加载（``allow_terminal=False``）完全一致：存在/匹配/可执行/
      租户绑定任一不符即返回 ``None`` 且不写状态。
    """
    from app.db.models.approval import (
        ApprovalRequest as ApprovalRequestModel,
    )
    from app.db.session import get_db

    # 先按预审批（pending）严格校验并取得快照；失败即返回 None（不写任何状态）。
    snapshot = load_durable_workflow_snapshot(request_id, allow_terminal=False)
    if snapshot is None:
        return None

    try:
        with get_db() as db:
            persisted = (
                db.query(ApprovalRequestModel)
                .filter(ApprovalRequestModel.request_no == request_id)
                .first()
            )
            if persisted is None:
                return None
            updated = (
                db.query(ApprovalRequestModel)
                .filter(
                    ApprovalRequestModel.request_no == request_id,
                    ApprovalRequestModel.status == "pending",
                    ApprovalRequestModel.business_type == "workflow_tool",
                )
                .update(
                    {"status": "approved", "approved_at": datetime.now()},
                    synchronize_session=False,
                )
            )
            if updated != 1:
                db.rollback()
                return None
            db.commit()
        return snapshot
    except _APPROVAL_STORAGE_ERRORS as exc:
        # 有界日志：不向日志暴露原始 DB/异常正文。
        logger.warning(
            "mark durable request approved failed request_no=%s type=%s",
            request_id,
            type(exc).__name__,
        )
        return None


def claim_batch_dispatch(request_id: str, plan: PlanGraph, context: dict[str, Any]) -> bool:
    """Claim a specific approved destructive dispatch once; a crash leaves unknown state."""
    from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
    from app.db.session import get_db

    try:
        with get_db() as db:
            row = db.query(ApprovalRequestModel).filter_by(request_no=request_id).first()
            if row is None or row.status != "approved":
                return False
            snapshot = _validated_snapshot(row)
            if (
                snapshot is None
                or plan_to_dict(snapshot["plan"]) != plan_to_dict(plan)
                or snapshot["runtime_context"] != context
            ):
                return False
            previous = row.business_data
            data = json.loads(previous or "{}")
            if "workflow_dispatch_claim" in data or "workflow_execution" in data:
                return False
            data["workflow_dispatch_claim"] = {"state": "unknown"}
            changed = (
                db.query(ApprovalRequestModel)
                .filter(
                    ApprovalRequestModel.id == row.id,
                    ApprovalRequestModel.status == "approved",
                    ApprovalRequestModel.business_data == previous,
                )
                .update(
                    {"business_data": json.dumps(data, ensure_ascii=False, default=str)},
                    synchronize_session=False,
                )
            )
            return bool(changed == 1)
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("batch dispatch claim failed request_no=%s", request_id)
        return False


def claim_agent_approval(
    request_id: str,
    *,
    agent_run_id: str,
    approved_step_id: str,
    approved_by: str = "",
    session=None,
    cross_module_checkpoint: dict[str, Any] | None = None,
) -> bool:
    """Atomically consume the exact durable approval before any business effect.

    A crashed claimant remains claimed and requires reconciliation instead of replay.
    """
    from contextlib import nullcontext

    from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
    from app.db.session import get_db

    if not isinstance(approved_by, str) or (
        approved_by
        and (
            not approved_by.isascii() or not approved_by.isdecimal() or approved_by.startswith("0")
        )
    ):
        return False
    try:
        with nullcontext(session) if session is not None else get_db() as db:
            row = db.query(ApprovalRequestModel).filter_by(request_no=request_id).first()
            if row is None or str(row.status) not in {"pending", "in_progress", "approved"}:
                return False
            saved = row.business_data or "{}"
            data = json.loads(saved)
            if (
                not isinstance(data, dict)
                or "agent_execution_claim" in data
                or "workflow_execution" in data
            ):
                return False
            snapshot = _validated_snapshot(row)
            if not snapshot:
                return False
            if cross_module_checkpoint is None:
                if (snapshot["agent_run_id"], snapshot["approved_step_id"]) != (
                    agent_run_id,
                    approved_step_id,
                ):
                    return False
            else:
                context = snapshot["runtime_context"]
                if (
                    session is None
                    or not approved_by
                    or context.get("cross_module_http") is not True
                    or context.get("cross_module_checkpoint") != cross_module_checkpoint
                    or cross_module_checkpoint.get("run_id") != agent_run_id
                    or str(row.applicant_id) != cross_module_checkpoint.get("user_id")
                    or str(row.tenant_id) != cross_module_checkpoint.get("tenant_id")
                    or len(snapshot["plan"].nodes) != 1
                    or snapshot["plan"].nodes[0].node_id != approved_step_id
                    or (data.get("tool_id"), data.get("action")) != ("elt_import", "execute")
                ):
                    return False
            data["agent_execution_claim"] = {
                "agent_run_id": agent_run_id,
                "approved_step_id": approved_step_id,
            }
            if approved_by:
                data["agent_execution_claim"]["approved_by"] = approved_by
            values: dict[Any, Any] = {
                ApprovalRequestModel.business_data: json.dumps(
                    data, ensure_ascii=False, default=str
                )
            }
            if approved_by:
                values.update(
                    {
                        ApprovalRequestModel.approved_by: int(approved_by),
                        ApprovalRequestModel.approved_at: datetime.now(),
                    }
                )
            changed = (
                db.query(ApprovalRequestModel)
                .filter(
                    ApprovalRequestModel.id == row.id,
                    ApprovalRequestModel.status.in_(["pending", "in_progress", "approved"]),
                    ApprovalRequestModel.business_data == saved,
                )
                .update(values, synchronize_session=False)
            )
            return int(changed) == 1
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("claim durable agent approval failed", exc_info=True)
        return False


def load_rejected_workflow_snapshot(request_id: str) -> dict[str, Any] | None:
    """Recover only the tenant-bound identity needed to cancel a rejected run."""
    from app.db.models.approval import ApprovalRequest as ApprovalRequestModel
    from app.db.session import get_db

    try:
        with get_db() as db:
            row = db.query(ApprovalRequestModel).filter_by(request_no=request_id).first()
            if row is None or str(row.status) != "rejected":
                return None
            return _validated_snapshot(row)
    except _APPROVAL_STORAGE_ERRORS:
        logger.warning("load rejected approval snapshot failed", exc_info=True)
        return None
