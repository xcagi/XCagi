"""Explicit admin follow-up. Never execute a customer note or replay a review."""
import json
from datetime import UTC, datetime
from uuid import UUID
from urllib.parse import urlencode

from fastapi import HTTPException

from app.application import support_employee_origin as origin
from app.application.agent_orchestrator.run_models import same_run_snapshot, utc_now_iso
from app.application.agent_orchestrator.runtime_context import request_runtime_context
from app.application.support_group_bindings import BindingConflict, CustomerIdentity, SupportScope, validate_scope


def require(condition, status=409):
    if not condition:
        raise HTTPException(status, "客服原任务、归属或工单证据无法核对")


def instant(value):
    try:
        date = datetime.fromisoformat(value)
        return date if date.tzinfo else date.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        raise HTTPException(409, "缺少可核对的回执时间") from None


async def review_ticket(api, request, ticket_id, body):
    context = request_runtime_context(request)
    scope = origin._authorized_request(request, context)
    require(scope and api._gate(request) is None, 403)
    keys = {"origin_id", "customer_tenant_id", "customer_owner_id", "market_user_id", "ticket_no"}
    require(set(body) in (keys, keys | {"approve_snapshot"}), 422)
    require(all(type(body[k]) is int and body[k] > 0 for k in keys - {"origin_id", "ticket_no"})
            and all(type(body[k]) is str and body[k].strip() for k in ("origin_id", "ticket_no"))
            and ticket_id > 0, 422)
    customer = CustomerIdentity(body["customer_tenant_id"], body["customer_owner_id"], body["market_user_id"])
    grant = SupportScope(int(scope["tenant"]), int(scope["owner"]), customer)
    repo = origin._repo()
    source = repo and repo.get(body["origin_id"])
    require(source, 404)
    correlation = (source.metadata.get("support_origin") or {}).get("correlation_id")
    require(correlation and origin._descriptor(source, scope, correlation), 403)
    task = repo.get_task(user_id=scope["owner"], tenant_id=scope["tenant"],
                         task_id=source.metadata["task_context"]["task_id"])
    require(task and task.attempt == 2)
    identity = {**{k: body[k] for k in keys}, "ticket_id": ticket_id, "review": task.active_run_id}

    def checkpoint(update=None):
        require(origin._authorized_request(request, context) == scope, 403)
        with repo.transaction() as db:
            locked = repo._lock_run_record(db, source.run_id)
            child = repo._lock_run_record(db, task.active_run_id)
            row = repo._lock_task_record(db, task, create=False)
            require(locked and child and not row.archived_at and row.active_run_id == task.active_run_id
                    and row.attempt == 2 and not repo._latest_control_record(db, source.run_id)
                    and not repo._latest_control_record(db, child.run_id))
            parent, run = map(repo._record_to_run, (locked, child))
            meta = json.loads(row.metadata_json)
            case = meta.get("support_case") or {}
            require(same_run_snapshot(parent, source) and origin._descriptor(parent, scope, correlation)
                    and case.get("origin") == source.run_id and case.get("reason") == parent.metadata.get("support_review")
                    and (case.get("accepted") is False or
                         (case.get("state") == "accepted" and case.get("claimed") and case.get("reply_id")))
                    and parent.metadata.get("non_retryable") is True
                    and not parent.metadata["support_origin"].get("public_query_sha256")
                    and origin.same_support_actor(parent, run)
                    and (run.metadata.get("recovery") or {}).get("state") != "manual_reconciliation_required"
                    and case.get("state") in {"reconcile", "awaiting_customer_binding", "bound", "verified",
                                              "report_unknown", "reported", "accepted", "reopened"}
                    and run.intent == "xiaox.runtime" and run.status == row.status == "completed"
                    and str(run.user_id) == scope["owner"] and not run.error and not run.tool_calls
                    and run.metadata.get("runtime_allowed_actions") == []
                    and run.metadata["task_context"]["task_id"] == task.task_id
                    and str(run.metadata["runtime_context"].get("tenant_id")) == scope["tenant"]
                    and run.metadata.get("_xiaox_input_data") == origin.support_review_evidence(parent))
            try:
                validate_scope(db, grant)
            except BindingConflict:
                require(False, 403)
            require(case.get("binding", identity) == identity)
            if update:
                require(case == previous)
                case.update(binding=identity, **update)
                meta.pop("support_case_next_action", None)
                if not case["accepted"]:
                    meta["support_case_next_action"] = {"action": "review_support_ticket", "blocked_on": case["state"]}
                row.metadata_json = json.dumps(meta, ensure_ascii=False)
                row.updated_at = utc_now_iso()
            return case, instant(run.created_at)

    previous, started = checkpoint()
    query = urlencode({"market_user_id": customer.market_user_id, "ticket_no": body["ticket_no"]})
    read_path = f"/api/customer-service/tickets/{ticket_id}/product-issue-review?{query}"
    detail = await api._customer_ticket_proxy(request, read_path)
    if not isinstance(detail, dict):
        return detail
    ticket = detail.get("ticket") or {}
    session = ticket.get("session_id")
    require(ticket.get("id") == ticket_id and ticket.get("user_id") == customer.market_user_id
            and ticket.get("ticket_no") == body["ticket_no"] and type(session) is int and session > 0
            and previous.get("session", session) == session and ticket.get("updated_at"))
    require(ticket.get("intent") == "product_issue" and not ticket.get("disposition"))
    evidence = ticket.get("evidence") or {}
    audits = [a for a in detail.get("audit_logs", []) if a.get("ticket_id") == ticket_id
              and a.get("actor_user_id") == customer.market_user_id]
    if previous.get("version"):
        require(instant(ticket["updated_at"]) >= instant(previous["version"]))
    require(not evidence.get("dispatch_revocation") and not ticket.get("dispatch_revocation"))
    supplements = (evidence.get("loop") or {}).get("supplements") or []
    challenge = "XCAGI-" + origin._canonical([identity, session])
    receipts = {(a.get("detail") or {}).get("supplement_sha256") for a in audits
                if a.get("event_type") == "ticket_supplemented" and a.get("session_id") == session
                and a.get("actor_type") == "user"}
    if not any(
        s.get("user_id") == customer.market_user_id and s.get("note") == challenge
        and origin._canonical(s) in receipts and instant(s.get("at")) >= started for s in supplements
    ):
        require(previous["state"] in {"reconcile", "awaiting_customer_binding"} and "approve_snapshot" not in body)
        checkpoint({"state": "awaiting_customer_binding", "session": session, "version": ticket["updated_at"]})
        return {"state": "awaiting_customer_binding", "customer_supplement": challenge, "accepted": False}

    resolution = evidence.get("resolution") or {}
    cycle = resolution.get("reopened_at")
    if cycle:
        started = max(started, instant(cycle))
    code = origin._canonical([identity, session, cycle])
    note = f"原单处理结果已核验，请在本工单确认原问题是否解决。如仍有问题，请补充复现情况。核对号 {code[:16]}"
    if previous.get("cycle") != cycle:
        require(cycle and "approve_snapshot" not in body)
        checkpoint({"cycle": cycle, "state": "reopened", "accepted": False, "acceptance": None,
                    "claimed": False, "snapshot": None, "reply_id": None, "message_id": None, "automatic": None})
        return {"state": "reopened", "accepted": False}
    proof = (detail.get("execution_overview") or {}).get("verification") or {}
    verified = (not evidence.get("fault_remains") and proof.get("repair_verified") is True and resolution.get("repair_verified") is True
                and proof.get("source") == resolution.get("repair_verified_by")
                and instant(resolution.get("repair_verified_at")) >= started)
    human_ready = (verified and proof.get("source") == "human_retest"
                   and detail.get("human_retest_reply_ready") is True
                   and ticket.get("status") == "awaiting_customer"
                   and not ticket.get("closed_at"))
    ready = human_ready or (verified and proof.get("source") == "corp_download_deployment"
             and resolution.get("state") == "awaiting_customer_verification"
             and not ticket.get("closed_at") and ticket.get("status") in {"open", "processing", "waiting_user"})
    fields = ("id", "ticket_no", "user_id", "session_id", "intent", "status", "updated_at", "evidence")
    snapshot = origin._canonical([ticket.get(k) for k in fields])
    state = "verified" if ready else "reopened" if resolution.get("state") == "reopened" else "bound"
    update = {"state": state, "accepted": False, "session": session, "version": ticket["updated_at"]}
    target = resolution.get("release_target") or {}
    shared = (verified and proof.get("release_bound") and target.get("host_sha")
              and target.get("ticket_id") == ticket_id and target.get("owner_user_id") == customer.market_user_id
              and target.get("action_id", 0) > resolution.get("reopen_after_action_id", 0))
    if previous.get("claimed") or shared or (verified and ticket.get("status") == "awaiting_customer" and not human_ready):
        transcript = await api._customer_ticket_proxy(
            request, read_path + "&include_transcript=true")
        require(isinstance(transcript, dict) and transcript.get("session_id") == session
                and (transcript.get("ticket") or {}).get("id") == ticket_id)
        messages = [m for m in transcript.get("messages", []) if m.get("ticket_id") == ticket_id
                    and m.get("role") == "assistant" and m.get("id") and instant(m.get("created_at")) >= started]
        # A platform report already on the original thread must not be re-sent.
        automatic = [m for m in messages if (m.get("payload") or {}).get("origin") == "corp_download_verification"
                     and m.get("content") and (previous.get("automatic") == m["id"] or
                     (not previous.get("claimed") and proof.get("source") == "corp_download_deployment"
                      and resolution.get("state") == "awaiting_customer_verification"))]
        if shared:
            automatic = [m for m in messages if m["id"] == detail.get("shared_notice_id")
                         and m.get("content") and (m.get("payload") or {}).get("origin") == "shared_release_available"]
        state = "report_unknown"
        replies = [a for a in detail.get("actions", []) if a.get("ticket_id") == ticket_id
                   and a.get("action_type") == "ticket.reply" and a.get("status") == "completed"
                   and a.get("target_type") == "session" and a.get("target_id") == str(session)
                   and a.get("request") == {"note": note} and (a.get("result") or {}).get("session_id") == session
                   and a.get("support_reply_request_id") == str(UUID(code[:32]))]
        posted = [m for m in messages if (m.get("payload") or {}).get("origin") == "admin_reply"
                  and m.get("content") == note]
        if len(automatic) == 1:
            update.update(automatic=automatic[0]["id"], claimed=True)
            replies = posted = automatic
        if (previous.get("claimed") or automatic) and len(replies) == len(posted) == 1:
            reply = replies[0]
            require(reply.get("id") and previous.get("reply_id") in (None, reply["id"]))
            require(previous.get("message_id") in (None, posted[0]["id"]))
            update.update(reply_id=reply["id"], message_id=posted[0]["id"])
            state = "reported"
            decision = (evidence.get("customer_decisions") or [{}])[-1]
            confirmed = (verified and proof.get("customer_confirmed") is True
                         and ticket.get("status") == resolution.get("state") == "resolved" and ticket.get("closed_at")
                         and ticket.get("decision_status") == "approved"
                         and resolution.get("closed_by_user_id") == customer.market_user_id)
            if shared and automatic and proof.get("source") == "customer_runtime_receipt":
                receipt = (evidence.get("host_receipts") or [{}])[-1]
                if (confirmed and receipt.get("verified") is True
                        and receipt.get("customer_confirmed") is True and receipt.get("request_sha256")
                        and receipt.get("owner_user_id") == customer.market_user_id
                        and resolution.get("verification_mode") == "customer_confirmation"
                        and all(receipt.get(k) == target[k] for k in (
                            "case_id", "version", "host_sha", "release_id", "signed_metadata_sha256", "ticket_id"))
                        and instant(receipt.get("received_at")) >= instant(reply.get("created_at"))
                        and any(a.get("event_type") == "customer_runtime_confirmed" and a.get("actor_type") == "user"
                                and a.get("session_id") == session and (a.get("detail") or {}).get("request_sha256")
                                == receipt["request_sha256"] for a in audits)):
                    state = "accepted"
                    update["acceptance"] = receipt["request_sha256"]
            elif resolution.get("state") == "reopened" or (not cycle and decision.get("decision") == "reopen"):
                state = "reopened"
            elif (confirmed and proof.get("source") == "customer_decision"
                  and decision.get("decision") == "resolved" and decision.get("user_id") == customer.market_user_id
                  and resolution.get("verification_mode") == "customer_decision" and decision.get("idempotency_key")
                  and any(a.get("event_type") == "customer_issue_resolved" and a.get("actor_type") == "user"
                          and a.get("session_id") == session
                          and a.get("detail", {}).get("idempotency_key") == decision["idempotency_key"] for a in audits)
                  and instant(decision.get("at")) >= max(instant(reply.get("created_at")),
                                                        instant(posted[0].get("created_at")))):
                state = "accepted"
                update["acceptance"] = origin._canonical(decision)
        update.update(state=state, accepted=state == "accepted")
        if state != "accepted":
            update["acceptance"] = None
    elif "approve_snapshot" in body:
        require(not previous.get("claimed") and source.status == "completed" and not source.error
                and source.final_output.get("support_origin_result", {}).get("handoff") is True
                and ready and previous.get("state") == "verified" and body["approve_snapshot"] == snapshot
                and previous.get("snapshot") == snapshot)
        checkpoint({**update, "state": "report_unknown", "claimed": True})
        response = await api.reply_admin_customer_service_ticket(request, ticket_id, {
            "request_id": str(UUID(code[:32])), "note": note, "expected_support_snapshot": snapshot})
        if not isinstance(response, dict):
            return response
        return await review_ticket(api, request, ticket_id, {k: body[k] for k in keys})
    else:
        update["snapshot"] = snapshot
    checkpoint(update)
    return {**update, **({"preview": note} if state == "verified" else {})}
