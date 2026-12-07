"""A bound owner's external reply can fill one pending text field on the original run."""

from __future__ import annotations

from copy import deepcopy

from app.application import kellai_binding_app_service as binding
from app.application.agent_orchestrator.clarification import ClarificationAnswerError
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
from app.application.agent_orchestrator.verification_kellai import verify_kellai_delivery
from app.application.tools.kellai import (
    delivery_origin,
    delivery_request_id,
    require_original_send_approval,
)
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest


def _same_owner(run, owner):
    stored = run.metadata.get("runtime_context") or {}
    return (
        run.user_id == str(owner["user_id"])
        and bool(stored.get("tenant_id"))
        and str(stored["tenant_id"]) == str(owner["tenant_id"])
        and all(
            not life or life == owner["life_id"]
            for life in (stored.get("life_id"), run.metadata.get("life_id"))
        )
    )


def owner_question(run, step_id, owner):
    """The existing kellai.send approves the complete text, recipient and question reference."""
    step = next((s for s in run.steps if s.step_id == step_id), None)
    if (
        not _same_owner(run, owner)
        or run.status != "waiting_user"
        or not step
        or (step.tool_id, step.action, step.status) != ("clarify", "ask", "waiting_user")
    ):
        raise ClarificationAnswerError("原任务没有等待该主人回答的问题")
    target = next((s for s in run.steps if s.node_id == step.params.get("target_node_id")), None)
    detail = step.params.get("clarification")
    fields = detail.get("missing_fields") if isinstance(detail, dict) else None
    question = step.params.get("question")
    if (
        not target
        or target.status != "pending"
        or not isinstance(question, str)
        or not question.strip()
        or not isinstance(fields, list)
        or len(fields) != 1
        or not isinstance(fields[0], str)
        or detail.get("reason") != "missing_required"
    ):
        raise ClarificationAnswerError("本渠道仅接受原任务单个缺失文本参数的答复")
    spec = get_tool_action_spec(target.tool_id, target.action)
    if (
        not spec
        or spec.input_schema.get("properties", {}).get(fields[0], {}).get("type") != "string"
    ):
        raise ClarificationAnswerError("该原始问题需要在任务界面回答")
    reference = canonical_digest(
        [
            run.run_id,
            step.step_id,
            step.started_at,
            step.params,
            target.step_id,
            target.tool_id,
            target.action,
            target.params,
            owner,
        ]
    )
    return {
        "field": fields[0],
        "send_params": {
            "owner_question": {"run_id": run.run_id, "step_id": step_id},
            "customer_id": owner["customer_id"],
            "channel_type": owner["channel_type"],
            "contact_id": owner["contact_id"],
            "content": f"{question}\n提问编号 {reference}",
        },
    }


def register_owner_question(params, context, request_id):
    """Bind the original request once, before the approved sender attempts its external write."""
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository

    target = params["owner_question"]
    repository = get_agent_run_repository()
    run = repository.get(target["run_id"])
    if run is None:
        raise PermissionError("原提问任务不存在")
    try:
        with binding.current_owner_contact(context) as owner:
            prepared = owner_question(run, target["step_id"], owner)
            if params != prepared["send_params"]:
                raise PermissionError("发送参数或联系人已不同于原提问")
            marker = {
                "step_id": target["step_id"],
                "send_run_id": context["run_id"],
                "send_step_id": context["step_id"],
                "request_id": request_id,
                "owner_binding_id": owner["owner_binding_id"],
                "life_id": owner["life_id"],
                "question_sha256": canonical_digest(params),
            }
            previous = run.metadata.get("kellai_owner_question")
            if previous == marker:
                return
            if (
                isinstance(previous, dict)
                and previous.get("step_id") == marker["step_id"]
                and previous.get("question_sha256") == marker["question_sha256"]
            ):
                raise PermissionError("原提问已关联另一发送请求，请核对该请求")
            original = deepcopy(run)
            run.metadata["kellai_owner_question"] = marker
            if not repository.save_if_unchanged(run, original, require_uncontrolled=True):
                raise PermissionError("原提问状态已变化")
    except ClarificationAnswerError as exc:
        raise PermissionError("原提问已失效") from exc


def resume_owner_reply(run, step_id, source, *, context, repository, orchestrator, queue):
    if not isinstance(source, dict) or set(source) != {
        "send_run_id",
        "send_step_id",
        "provider_message_id",
    }:
        raise ClarificationAnswerError("必须提供原提问发送任务、发送步骤及渠道入站消息编号")
    if (
        not all(
            isinstance(source[k], str) and 0 < len(source[k]) <= 160
            for k in ("send_run_id", "send_step_id")
        )
        or type(source["provider_message_id"]) is not int
        or not 1 <= source["provider_message_id"] <= 2_147_483_647
    ):
        raise ClarificationAnswerError("原提问或入站消息编号无效")

    owner = binding.owner_contact_for(context)
    question = owner_question(run, step_id, owner)
    marker = run.metadata.get("kellai_owner_question")
    if not isinstance(marker, dict) or (
        marker.get("step_id") != step_id
        or marker.get("owner_binding_id") != owner["owner_binding_id"]
        or marker.get("question_sha256") != canonical_digest(question["send_params"])
        or any(marker.get(k) != source[k] for k in ("send_run_id", "send_step_id"))
    ):
        raise ClarificationAnswerError("入站通知没有关联这个原始提问的已批准发送")
    sent = repository.get(source["send_run_id"])
    if sent is None or not _same_owner(sent, owner):
        raise ClarificationAnswerError("原提问发送任务与当前主人不一致")
    step = next((s for s in sent.steps if s.step_id == source["send_step_id"]), None)
    grant = sent.metadata.get("approval_receipt") or {}
    if (
        step is None
        or (step.tool_id, step.action) != ("kellai", "send")
        or step.params != question["send_params"]
        or grant.get("step_id") != step.step_id
        or not grant.get("approved_by")
        or grant.get("tool_id") != "kellai"
        or grant.get("action") != "send"
    ):
        raise ClarificationAnswerError("未找到这个原始问题发给已绑定联系人的发送审批")
    try:
        require_original_send_approval(sent, step)
    except PermissionError as exc:
        raise ClarificationAnswerError("原始发送审批尚未核实") from exc
    calls = [
        call
        for call in sent.tool_calls
        if call.step_id == step.step_id
        and (call.tool_id, call.action, call.params) == ("kellai", "send", step.params)
    ]
    if len(calls) != 1:
        raise ClarificationAnswerError("无法唯一确认获批提问的原始发送记录")
    proof = verify_kellai_delivery(sent, step, calls[0], context)
    if proof["status"] != "verified":
        raise ClarificationAnswerError("原始提问的送达尚未核实")
    original = proof["checks"][0]["evidence"]
    request_id = delivery_request_id(sent.run_id, step.step_id)
    reply = binding.read_owner_reply(context, request_id, source["provider_message_id"])
    origin = delivery_origin(sent)
    if (
        not all(origin.values())
        or any(reply.get(k) != v for k, v in origin.items())
        or reply.get("source") != "chatwoot_api"
        or reply.get("direction") != "inbound"
        or reply.get("channel_type") != "chatwoot"
        or reply.get("request_id") != request_id
        or reply.get("provider_message_id") != str(source["provider_message_id"])
        or not original.get("provider_message_id")
        or reply.get("reply_to_provider_message_id") != original["provider_message_id"]
        or reply.get("contact_id") != owner["contact_id"]
        or reply.get("provider_contact_id") != owner["provider_contact_id"]
        or not isinstance(reply.get("content"), str)
        or not 0 < len(reply["content"].strip()) <= 8000
    ):
        raise ClarificationAnswerError("渠道原件未能核实主人的身份或回复所指向的原始问题")
    evidence = {
        "request_id": request_id,
        **origin,
        **source,
        "question_step_id": step_id,
        "reply_to_provider_message_id": original["provider_message_id"],
        "life_id": owner["life_id"],
        "owner_binding_id": owner["owner_binding_id"],
        "content_sha256": canonical_digest(reply["content"]),
    }
    with binding.current_owner_contact(context, owner):
        return orchestrator.stage_clarification_answer(
            run.run_id,
            step_id=step_id,
            parameters={question["field"]: reply["content"]},
            requested_by=run.user_id,
            queue=queue,
            expected_run=run,
            owner_reply_evidence=evidence,
        )
