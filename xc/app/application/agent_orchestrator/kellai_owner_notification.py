"""Stage owner notices from source-ledger events using the existing approval and send runtime."""

from copy import deepcopy

from app.application import kellai_binding_app_service as binding
from app.application.agent_orchestrator.kellai_owner_question import same_owner
from app.application.agent_orchestrator.result_verification import verified_effect_receipt
from app.application.agent_orchestrator.task_models import control_stops_execution
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def notification_params(source, event_id, owner):
    if not same_owner(source, owner) or any(
        step.tool_id == "kellai" and "owner_notification" in step.params for step in source.steps
    ):
        raise PermissionError("不能为这个原任务向已绑定主人发送通知")
    matches = [e for e in source.events if e.run_id == source.run_id and e.event_id == event_id]
    if len(matches) != 1:
        raise ValueError("原任务没有这个唯一事件")
    event = matches[0]
    if event.event_type == "task.approval_required":
        step = next((s for s in source.steps if s.step_id == event.data.get("step_id")), None)
        if (
            source.status != "waiting_user"
            or not step
            or step.status != "waiting_user"
            or (step.node_id, step.tool_id, step.action)
            != tuple(event.data.get(k) for k in ("node_id", "tool_id", "action"))
        ):
            raise ValueError("待审批进度已过时")
        status = "有一步等待审批"
    elif (
        event.event_type == "run.completed"
        and source.status == "completed"
        and source.steps
        and all(verified_effect_receipt(source, step) for step in source.steps)
    ):
        status = "已完成，全部步骤的原始结果已独立核实"
    else:
        raise ValueError("当前事件缺少可通知的进度或独立完成凭据")
    return {
        "customer_id": owner["customer_id"],
        "channel_type": owner["channel_type"],
        "contact_id": owner["contact_id"],
        "content": f"任务 {source.run_id} {status}。\n事件编号 {event_id}",
        "owner_notification": {
            "run_id": source.run_id,
            "event_id": event_id,
            "owner_binding_id": owner["owner_binding_id"],
        },
    }


def _record(source, event_id):
    return (source.metadata.get("kellai_owner_notifications") or {}).get(event_id)


def _marker(params, run_id, step_id):
    return {"send_run_id": run_id, "send_step_id": step_id, "params_sha256": canonical_digest(params)}


def prepare_owner_notification(source, event_id, *, context, repository, orchestrator):
    owner = binding.owner_contact_for(context)
    params = notification_params(source, event_id, owner)
    plan = PlanGraph(
        plan_id="owner_notice_" + canonical_digest([source.run_id, event_id]),
        intent="通知主人原任务状态",
        nodes=[
            WorkflowNode(
                node_id="notify", tool_id="kellai", action="send", params=params,
                risk="high", idempotent=False,
            )
        ],
    )
    # The producer's session, task/step IDs and automatic execution preferences cannot
    # choose a new send identity or authorize delivery. Native approval happens on /continue.
    send_context = {
        key: deepcopy(context[key])
        for key in ("user_id", "tenant_id", "_actor_authorization", "_mod_authorization", "mod_id", "workspace_root")
        if key in context
    }
    send = orchestrator.start_task_from_plan(
        user_id=source.user_id, message=plan.intent, plan=plan, runtime_context=send_context, persist=False,
    )
    if len(send.steps) != 1 or send.steps[0].params != params:
        raise PermissionError("任务计划或原通知授权已变化")
    marker = _marker(params, send.run_id, send.steps[0].step_id)
    with binding.current_owner_contact(context, owner):
        previous = _record(source, event_id)
        if previous is not None and previous != marker:
            raise PermissionError("该原事件已有不同的主人通知，请核对原任务")
        prior = deepcopy(source)
        source.metadata.setdefault("kellai_owner_notifications", {})[event_id] = marker
        if not repository.save_if_unchanged(source, prior, require_uncontrolled=True):
            raise ValueError("原任务已被人工控制或发生变化")
        # A producer that crashed between these commits recreates the same approval task.
        return repository.create_task_run(send, initial_only=False)[0]


def guard_owner_notification(params, context):
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository

    ref = params["owner_notification"]
    repository = get_agent_run_repository()
    with binding.current_owner_contact(context) as owner:
        source = repository.get(ref["run_id"])
        if source is None or control_stops_execution(repository.latest_task_control(ref["run_id"])):
            raise PermissionError("原任务不存在或已被主人停止")
        expected = _marker(params, context["run_id"], context["step_id"])
        try:
            valid = notification_params(source, ref["event_id"], owner) == params
        except ValueError as exc:
            raise PermissionError("原任务的通知凭据已变化") from exc
        if not valid or _record(source, ref["event_id"]) != expected:
            raise PermissionError("通知与原事件、审批任务或当前主人绑定不符")
        if not repository.save_if_unchanged(source, deepcopy(source), require_uncontrolled=True):
            raise PermissionError("原任务已变化，通知停止")
