"""Complete the original ordinary ERP approval in the signed queue transaction."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.application.agent_orchestrator.approval_grant import ApprovalGrantError, waiting_step
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec


def settle_registered_write_approval(db: Session, run: AgentRun, principal_id: str) -> None:
    original = run.metadata.get("plan") or {}
    metadata = original.get("metadata") or {}
    if metadata.get("source") != "erp_agent_capability_tool":
        return
    step = waiting_step(run)
    spec = get_tool_action_spec(step.tool_id, step.action) if step else None
    if not step or not spec or spec.policy.get("action_class") != "business_db.write":
        return

    from app.application.approval_workspace.access import (
        can_review_workflow,
        is_workflow_request,
        supported_approval_flow,
    )
    from app.application.approval_workspace.decisions import _active_decision_actor
    from app.application.approval_workspace.repository import ordered_nodes
    from app.application.workflow.approval_persistence import (
        _validated_snapshot,
        claim_agent_approval,
    )
    from app.application.workflow.workflow_types import plan_fingerprint, plan_from_dict
    from app.db.models.approval import ApprovalRecord, ApprovalRequest
    from app.infrastructure.tenant_scope import tenant_scope

    request_no = run.metadata.get("approval_request_id")
    if not request_no and step.node_id not in (metadata.get("approval_required_node_ids") or ()):
        return
    tenant = str((run.metadata.get("runtime_context") or {}).get("tenant_id") or "")
    if not request_no or not principal_id.isdecimal() or not tenant.isdecimal():
        raise ApprovalGrantError("缺少原业务审批或企业范围")
    actor = int(principal_id)
    row = (
        db.query(ApprovalRequest)
        .filter_by(request_no=request_no, tenant_id=int(tenant))
        .with_for_update(nowait=True)
        .one_or_none()
    )
    if (
        row is None
        or not is_workflow_request(row)
        or row.status != "pending"
        or row.current_node_id is not None
        or row.applicant_id != actor
        or not _active_decision_actor(db, row, actor)
        or not can_review_workflow(db, row, actor)
    ):
        raise ApprovalGrantError("原审批已变化或需要在审批工作台核对")
    nodes = ordered_nodes(db, row.flow_id)
    if len(nodes) != 1 or not supported_approval_flow(row.flow, nodes):
        raise ApprovalGrantError("多节点或专用审批须在原工作台处理")
    audit_node = nodes[0]
    plan = plan_from_dict(original)
    with tenant_scope(int(tenant)):
        snapshot = _validated_snapshot(row)
        if (
            not snapshot
            or plan is None
            or len(plan.nodes) != 1
            or plan_fingerprint(snapshot["plan"]) != plan_fingerprint(plan)
            or not claim_agent_approval(
                request_no,
                agent_run_id=run.run_id,
                approved_step_id=step.node_id,
                approved_by=principal_id,
                session=db,
            )
        ):
            raise ApprovalGrantError("原审批与已签名的任务步骤不匹配")
    row.status = "approved"
    row.current_node_order = (row.current_node_order or 0) + 1
    db.add(
        ApprovalRecord(
            request_id=row.id,
            tenant_id=row.tenant_id,
            node_id=audit_node.id,
            node_name=audit_node.node_name,
            node_order=audit_node.node_order,
            approver_id=actor,
            action="approve",
            opinion="通过原任务的签名审批确认",
            is_passed=True,
        )
    )
