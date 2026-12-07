"""Observe direct replies to explicitly dispatched owner questions on the host dispatcher."""

from __future__ import annotations

import logging
from copy import deepcopy

from sqlalchemy import JSON, case, cast, func, select

from app.application import kellai_binding_app_service as binding
from app.application.agent_orchestrator.clarification import ClarificationAnswerError
from app.application.agent_orchestrator.worker_repository import execution_queue_for_runs
from app.db.models.agent import AgentRunRecord
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
from app.infrastructure.kellai_client import KellaiRequestError, request_kellai

logger = logging.getLogger(__name__)
_MARKER = "kellai_owner_question"
_CURSOR = "kellai_owner_reply_cursor"


def _pending_rows(repository, after):
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        return []
    with repository.transaction(read_only=True) as db:
        dialect = db.get_bind().dialect.name
        column = AgentRunRecord.payload_json
        if dialect == "sqlite":
            payload = case((func.json_valid(column) == 1, column), else_="{}")
            marked = func.json_type(payload, f"$.metadata.{_MARKER}") == "object"
        elif dialect == "postgresql":
            payload = cast(
                case((func.pg_input_is_valid(column, "jsonb"), column), else_="{}"), JSON
            )
            marked = (
                func.json_typeof(func.json_extract_path(payload, "metadata", _MARKER)) == "object"
            )
        else:
            return []
        return list(
            db.scalars(
                select(AgentRunRecord.run_id)
                .where(
                    AgentRunRecord.status == "waiting_user",
                    AgentRunRecord.run_id > after,
                    marked,
                )
                .order_by(AgentRunRecord.run_id)
                .limit(8)
            )
        )


def _scan_question(repository, run, stopped):
    from app.application.agent_orchestrator.kellai_owner_question import (
        owner_question,
        resume_owner_reply,
    )
    from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
    from app.application.tools.kellai import delivery_request_id
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    marker = run.metadata.get(_MARKER)
    if run.status != "waiting_user" or not isinstance(marker, dict):
        return False
    if not all(
        isinstance(marker.get(key), str) and marker[key]
        for key in (
            "step_id",
            "send_run_id",
            "send_step_id",
            "request_id",
            "owner_binding_id",
            "life_id",
            "question_sha256",
        )
    ):
        return False
    context = run.metadata.get("runtime_context") or {}
    owner = binding.owner_contact_for(context)
    if (
        marker["life_id"] != owner["life_id"]
        or marker["owner_binding_id"] != owner["owner_binding_id"]
    ):
        return False
    question = owner_question(run, marker["step_id"], owner)
    request_id = delivery_request_id(marker["send_run_id"], marker["send_step_id"])
    if marker["request_id"] != request_id or marker["question_sha256"] != canonical_digest(
        question["send_params"]
    ):
        return False
    prior = run.metadata.get(_CURSOR) or {}
    prior = prior if isinstance(prior, dict) and prior.get("request_id") == request_id else {}
    after = prior.get("after_id", 0)
    retry_floor = prior.get("retry_after_id")
    if type(after) is not int or not 0 <= after <= 2**63 - 1 or stopped():
        return False
    if retry_floor is not None and (type(retry_floor) is not int or not 0 <= retry_floor <= after):
        return False
    ticket = binding.scoped_connection(context=context, scope="customer_conversations.read")
    data = request_kellai(
        f"messages/requests/{request_id}/provider-replies?after_id={after}", ticket
    ).get("data")
    if (
        not isinstance(data, dict)
        or data.get("source") != "kellai_inbox"
        or type(data.get("has_more")) is not bool
        or data.get("request_id") != request_id
        or data.get("contact_id") != owner["contact_id"]
    ):
        return False
    next_id, rows = data.get("next_after_id"), data.get("replies")
    if type(next_id) is not int or not after <= next_id <= 2**63 - 1 or not isinstance(rows, list):
        return False
    last_seen = after
    finished_page = True
    for item in rows:
        if stopped():
            finished_page = False
            break
        if not isinstance(item, dict):
            return False
        sequence, message_id = item.get("cursor_id"), item.get("provider_message_id")
        if (
            type(sequence) is not int
            or not last_seen < sequence <= next_id
            or type(message_id) is not int
            or not 0 < message_id <= 2**31 - 1
            or not isinstance(item.get("provider_contact_id"), str)
            or not item["provider_contact_id"].isascii()
            or not item["provider_contact_id"].isdecimal()
        ):
            return False
        last_seen = sequence
        if item["provider_contact_id"] != owner["provider_contact_id"]:
            continue
        # Candidates carry no answer text or authority. The common consumer
        # reads both originals and orders the answer against revocation and CAS.
        source = {
            "send_run_id": marker["send_run_id"],
            "send_step_id": marker["send_step_id"],
            "provider_message_id": message_id,
        }
        try:
            resumed = resume_owner_reply(
                run,
                marker["step_id"],
                source,
                context=context,
                repository=repository,
                orchestrator=AgentOrchestrator(repository=repository),
                queue=execution_queue_for_runs(repository),
            )
            return resumed is not None
        except (ClarificationAnswerError, binding.KellaiAuthorizationError, KellaiRequestError):
            # A temporarily unverifiable or malformed answer should neither
            # disappear nor monopolize later valid replies on the same thread.
            retry_floor = sequence - 1 if retry_floor is None else min(retry_floor, sequence - 1)
    checkpoint = next_id if finished_page else last_seen
    if finished_page and not data["has_more"] and retry_floor is not None:
        checkpoint, retry_floor = retry_floor, None
    changed = {"request_id": request_id, "after_id": checkpoint}
    if retry_floor is not None:
        changed["retry_after_id"] = retry_floor
    if changed != prior and (checkpoint != after or prior or retry_floor is not None):
        candidate = deepcopy(run)
        candidate.metadata[_CURSOR] = changed
        with binding.current_owner_contact(context, owner):
            repository.save_if_unchanged(
                candidate, run, require_uncontrolled=True, require_unleased=True
            )
    return False


def reconcile_owner_replies(*, repository, stopped, cursor):
    if stopped():
        return 0
    rows = _pending_rows(repository, cursor.get("after", ""))
    if not rows:
        cursor.clear()
        return 0
    count = 0
    for run_id in rows:
        if stopped():
            break
        cursor["after"] = run_id
        run = repository.get(run_id)
        if run is None:
            continue
        try:
            count += _scan_question(repository, run, stopped)
        except (
            binding.KellaiAuthorizationError,
            AgentModAuthorizationError,
            KellaiRequestError,
            ClarificationAnswerError,
        ) as exc:
            # Keep the answer cursor on transient reads, expired authority or an
            # ineligible reply. Other waiting owners still get their own turn.
            logger.debug("Owner reply still pending (%s)", type(exc).__name__)
    return count
