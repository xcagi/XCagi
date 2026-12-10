"""Select due SQL runs for verification recovery using the same eligibility in both engines."""
from __future__ import annotations

from typing import Any

from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

VERIFICATION_RECOVERY_KEY = "verification_recovery"
_KEY = VERIFICATION_RECOVERY_KEY
_MAX_ATTEMPT = 2**63 - 2
_DONE = {"queued", "observed", "not_recoverable"}
_OBSERVABLE_RUN_STATES = ("blocked", "failed", "running", "unknown")


def _eligible(run, now: float) -> bool:
    from app.application.agent_orchestrator.result_verification import PROTOCOL

    state = run.metadata.get(_KEY)
    if state is None:
        state = {}
    if not isinstance(state, dict):
        return False
    status = state.get("status")
    if status is not None and not isinstance(status, str):
        return False
    for key in ("lease_until", "next_attempt_at"):
        clock = state.get(key, 0)
        if type(clock) not in (int, float) or not 0 <= clock <= now:
            return False
    attempt = state.get("attempt", 0)
    if type(attempt) is not int or not 0 <= attempt <= _MAX_ATTEMPT:
        return False
    return bool(
        run.status in _OBSERVABLE_RUN_STATES
        and (run.metadata.get("verification") or {}).get("protocol") == PROTOCOL
        and (
            state.get("status") not in _DONE
            # Older observers used this terminal verdict for expired leases and denials alike.
            or (state.get("status"), state.get("reason_code"))
            == ("observed", "verification_finalization_blocked")
            or (
                state.get("status") == "not_recoverable"
                and state.get("reason_code") == "verification_receipt_not_observable"
                and not state.get("para_ack_checked")
                and (run.metadata.get("runtime_context") or {}).get("source") == "super_employee"
            )
        )
    )


def _candidates(repository, now: float, limit: int):
    """Filter due original rows before LIMIT, including recovery after startup."""
    from sqlalchemy import JSON, BigInteger, Float, and_, case, cast, func, or_
    from sqlalchemy.sql.elements import ColumnElement

    from app.application.agent_orchestrator.result_verification import PROTOCOL
    from app.application.agent_orchestrator.task_execution_sql_repository import (
        SQLAlchemyTaskExecutionRepository,
    )
    from app.db.models.agent import AgentRunRecord as Run
    from app.db.models.agent import AgentTaskExecutionRecord as Execution

    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        # Automatic recovery requires the durable, paired run/queue transaction.
        return []
    repository._ensure_schema()
    SQLAlchemyTaskExecutionRepository(session_factory=repository._session_factory)._ensure_schema()
    with repository._session_scope(read_only=True) as db:
        column = Run.payload_json
        dialect = db.get_bind().dialect.name
        payload: ColumnElement[Any]
        if dialect == "sqlite":
            payload = case((func.json_valid(column) == 1, column), else_="{}")

            def field(*path):
                return func.json_extract(payload, "$." + ".".join(path))

            def field_type(*path):
                return func.json_type(payload, "$." + ".".join(path))

            string_type = "text"

        elif dialect == "postgresql":
            payload = cast(
                case((func.pg_input_is_valid(column, "jsonb"), column), else_="{}"), JSON
            )

            def field(*path):
                return func.json_extract_path_text(payload, *path)

            def field_type(*path):
                return func.json_typeof(func.json_extract_path(payload, *path))

            string_type = "string"

        else:
            return []

        def valid_number(key: str, *, integer: bool = False):
            path = ("metadata", _KEY, key)
            kind, raw = field_type(*path), field(*path)
            if dialect == "postgresql":
                # Apply the cast inside CASE. PostgreSQL can reorder WHERE predicates.
                valid = and_(
                    kind == "number",
                    func.pg_input_is_valid(raw, "bigint" if integer else "double precision"),
                )
                value = cast(raw, BigInteger if integer else Float)
            else:
                valid = kind == "integer" if integer else kind.in_(("integer", "real"))
                value = raw
            # Only absent legacy fields have a zero default. Invalid fields stay unknown.
            return case((kind.is_(None), 0), (valid, value)).between(
                0, _MAX_ATTEMPT if integer else now
            )

        rows = (
            db.query(Run)
            .join(Execution, Execution.run_id == Run.run_id)
            .filter(
                Run.status.in_(_OBSERVABLE_RUN_STATES),
                Execution.state.in_(("blocked", "failed", "unknown")),
                Execution.user_id == Run.user_id,
                Execution.tenant_id
                == func.coalesce(field("metadata", "runtime_context", "tenant_id"), ""),
                Execution.task_id
                == func.coalesce(
                    func.nullif(field("metadata", "task_context", "task_id"), ""), Run.run_id
                ),
                func.coalesce(Execution.lease_owner, "") == "",
                func.coalesce(Execution.lease_expires_at, "") == "",
                or_(
                    and_(
                        Execution.state == "failed", func.coalesce(Execution.finished_at, "") != ""
                    ),
                    and_(
                        Execution.state.in_(("blocked", "unknown")),
                        func.coalesce(Execution.finished_at, "") == "",
                    ),
                ),
                field("metadata", "verification", "protocol") == PROTOCOL,
                # Reject malformed observation state before LIMIT, not after it.
                func.coalesce(field_type("metadata", _KEY), "null").in_(("object", "null")),
                func.coalesce(field_type("metadata", _KEY, "status"), "null").in_(
                    (string_type, "null")
                ),
                or_(
                    func.coalesce(field("metadata", _KEY, "status"), "").notin_(_DONE),
                    and_(
                        field("metadata", _KEY, "status") == "observed",
                        field("metadata", _KEY, "reason_code")
                        == "verification_finalization_blocked",
                    ),
                    and_(
                        field("metadata", _KEY, "status") == "not_recoverable",
                        field("metadata", _KEY, "reason_code")
                        == "verification_receipt_not_observable",
                        field("metadata", _KEY, "para_ack_checked").is_(None),
                        field("metadata", "runtime_context", "source") == "super_employee",
                    ),
                ),
                valid_number("next_attempt_at"),
                valid_number("lease_until"),
                valid_number("attempt", integer=True),
            )
            .order_by(Run.updated_at.asc(), Run.run_id.asc())
            .limit(limit)
        )
        return [
            run
            for row in rows
            if (run := repository._record_to_run(row)) is not None and _eligible(run, now)
        ]
