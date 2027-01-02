"""SQLAlchemy implementation of the durable Agent task execution queue."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from functools import lru_cache
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import and_, bindparam, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from xcagi_core import QUEUE_RECORD_FIELDS

from app.application.agent_orchestrator.queue_claim_filters import (
    claimable_fields,
    intact_approval,
    observation_unleased,
    queue_snapshot,
    unleased_queue_row,
)
from app.application.agent_orchestrator.run_models import AgentRun, utc_now_iso
from app.application.agent_orchestrator.task_execution_models import (
    AgentTaskExecution,
    ExecutionControlConflict,
    ExecutionStorage,
    approval_expiry,
    approval_outcome,
    approval_timeout_fields,
    approval_timeout_run,
    approval_window,
    can_park_unclaimed_execution,
    cancellation_preserves_unknown,
    claim_enqueue_key,
    claim_fields,
    dispatched_run_state,
    enqueue_fields,
    execution_identity,
    execution_update,
    lease_fields,
    owns_lease,
    projected_execution_records,
    queue_transition,
    record_open_effect,
    record_to_execution,
    remember_approval_timeout,
    require_execution_identity,
    same_execution_run,
    stage_enqueue,
    valid_claim,
)
from app.domain.task_lifecycle.adapters import (
    APPROVAL_STATES,
    LEASED_STATES,
    WAITING_STATES,
)
from app.domain.task_lifecycle.control import (
    SessionBook,
    TaskLifecycleError,
    approval_actor_allowed,
    record_queue_event,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS, is_database_lock_error

if TYPE_CHECKING:
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord


_CLAIM_WINDOW = 8
_BUSY_SCAN_SECONDS = 0.25


@lru_cache(maxsize=1)
def _queue_record_projection():
    """Cache only the SQL shape; every read supplies fresh IDs and a new scoped session."""
    from app.db.models.agent import AgentTaskExecutionRecord as Row

    columns = [getattr(Row, key) for key in QUEUE_RECORD_FIELDS]
    return select(*columns).where(Row.run_id.in_(bindparam("ids", expanding=True)))


def owned_claim(query: Any, owner: str, count: int | None) -> Any:
    """Apply the generation fence. The caller tests expiry at its final write."""
    from app.db.models.agent import AgentTaskExecutionRecord as Row

    return query.filter(
        Row.state.in_(tuple(LEASED_STATES)), Row.lease_owner == owner, Row.execution_count == count
    )


def _locked_receipt(db: Session, row: AgentTaskExecutionRecord, *, skip_locked: bool = False) -> Any:
    from app.db.models.task_lifecycle import TaskLifecycleRecord

    return (
        db.query(TaskLifecycleRecord.body_json)
        .filter_by(module="agent", tenant_id=str(row.tenant_id or ""), task_id=row.run_id)
        .with_for_update(skip_locked=skip_locked)
    )


def _available_claims(db: Session, query: Any) -> Iterator[tuple[AgentTaskExecutionRecord, Any]]:
    """Count readable candidates only. Bound extra work on a contended poll."""
    from app.db.models.agent import AgentTaskExecutionRecord

    rows = query.with_for_update(of=AgentTaskExecutionRecord, skip_locked=True).yield_per(1)
    deadline = monotonic() + _BUSY_SCAN_SECONDS
    readable = 0
    for scanned, (candidate, payload) in enumerate(rows, start=1):
        if payload is not None:
            # PostgreSQL cannot lock the nullable side of the outer join.
            history = _locked_receipt(db, candidate, skip_locked=True).one_or_none()
            if history is None:
                if scanned >= _CLAIM_WINDOW and monotonic() >= deadline:
                    return
                continue
            payload = history[0]
        yield candidate, payload
        readable += 1
        if readable == _CLAIM_WINDOW or (scanned >= _CLAIM_WINDOW and monotonic() >= deadline):
            return


def _lock_first_queue_insertion(db: Session, run_id: str) -> None:
    """PostgreSQL cannot lock an absent queue row; lock its durable parent instead."""
    from sqlalchemy import inspect

    from app.db.models.agent import AgentRunRecord

    if db.get_bind().dialect.name == "postgresql" and inspect(db.connection()).has_table(
        AgentRunRecord.__tablename__
    ):
        # A standalone queue can precede run storage. An observer can only
        # exist after the associated run is committed and visible.
        db.query(AgentRunRecord.run_id).filter_by(run_id=run_id).with_for_update().first()


def fence_unleased_observation(db: Session, run_id: str) -> bool:
    """Hold the unleased queue row until the original observation CAS commits."""
    from app.db.models.agent import AgentTaskExecutionRecord as Record

    query = db.query(Record).filter_by(run_id=run_id)
    if query.filter(observation_unleased()).update(
        {Record.updated_at: Record.updated_at}, synchronize_session=False
    ):
        return True
    if query.first() is not None:
        return False
    # SQLite's preceding UPDATE already owns the writer lock, even on a
    # miss. On PostgreSQL first enqueue and historical no-queue observations
    # share the parent lock. Yield if enqueue won while we were waiting.
    _lock_first_queue_insertion(db, run_id)
    return query.first() is None


def _begin_queue_write(db: Session) -> None:
    connection = db.connection()
    if connection.dialect.name == "sqlite" and not getattr(
        connection.connection.driver_connection, "in_transaction", False
    ):
        # A savepoint may never be the outer transaction of an approval write.
        connection.exec_driver_sql("BEGIN IMMEDIATE")


@contextmanager
def poll_write_budget(db: Session, *, sqlite_only: bool = False) -> Iterator[Connection]:
    """Limit observer lock waits without relaxing a shorter caller timeout."""
    connection = db.connection()
    sql = connection.exec_driver_sql
    if connection.dialect.name == "postgresql" and not sqlite_only:
        # PostgreSQL zero is unlimited. SET LOCAL ends at commit or rollback.
        timeout = int(sql("SELECT setting FROM pg_settings WHERE name = 'lock_timeout'").scalar_one())
        if timeout == 0 or timeout > 50:
            sql("SET LOCAL lock_timeout = '50ms'")
    if connection.dialect.name != "sqlite":
        yield connection
        return
    budget = int(sql("PRAGMA busy_timeout").scalar_one())
    try:
        if budget > 50:
            sql("PRAGMA busy_timeout=50")
        yield connection
    finally:
        # SQLite stores the timeout on the pooled connection. Restore it
        # as soon as the writer is acquired, including a failed attempt.
        if budget > 50:
            sql(f"PRAGMA busy_timeout={budget}")


def _begin_poll_write(db: Session) -> None:
    with poll_write_budget(db, sqlite_only=True) as connection:
        if connection.dialect.name == "sqlite":
            _begin_queue_write(db)


def _begin_worker_write(db: Session) -> None:
    """Bound fresh SQLite writer admission only, never replay the transaction body."""
    bind = db.get_bind()
    if not isinstance(bind, Engine) or db.bind is not bind or bind.dialect.name != "sqlite" or db.in_transaction():
        _begin_queue_write(db)
        return
    deadline = monotonic() + _BUSY_SCAN_SECONDS
    while True:
        try:
            _begin_poll_write(db)
            return
        except OperationalError as exc:
            if exc.connection_invalidated or not is_database_lock_error(exc) or monotonic() >= deadline:
                raise
            db.rollback()
            sleep(min(0.005, max(0, deadline - monotonic())))


def _queue_history(db: Session, *columns: Any) -> Any:
    """Read receipts only for the exact tenant and task of each candidate."""
    from app.db.models.agent import AgentTaskExecutionRecord as Queue
    from app.db.models.task_lifecycle import TaskLifecycleRecord as Lifecycle

    return db.query(*columns, Lifecycle.body_json).outerjoin(
        Lifecycle,
        and_(
            Lifecycle.module == "agent",
            Lifecycle.tenant_id == Queue.tenant_id,
            Lifecycle.task_id == Queue.run_id,
        ),
    )


def _effect_run(saved: AgentRunRecord | None, row: AgentTaskExecutionRecord) -> AgentRun | None:
    """Only a matching durable run can reduce the candidate's open effects."""
    from app.application.agent_orchestrator.run_record_mapping import _record_to_run

    if saved is None:
        return None
    run = _record_to_run(saved)
    if not same_execution_run(run, row) or run is None:
        return None
    return run if saved.user_id == run.user_id and saved.status == run.status else None


def _elapsed_approval_rows(
    db: Session, current: str, timeout_seconds: float
) -> list[AgentTaskExecutionRecord]:
    from app.db.models.agent import AgentTaskExecutionRecord as Queue

    # Missing legacy rows still use updated_at, invalid times remain pending.
    waiting = _queue_history(db, Queue.run_id, Queue.updated_at).filter(intact_approval(db))
    due_ids = []
    for run_id, updated_at, payload in waiting.yield_per(256):
        try:
            body = SessionBook.decode_body(payload, strict=True)
        except TaskLifecycleError:
            # Keep corrupt receipts pending without blocking unrelated work.
            continue
        if approval_window(body, updated_at, current, timeout_seconds, True) is not None:
            due_ids.append(run_id)
    # Only due rows need full queue objects. Re-read their current state here
    # and their original clock again under the normal settlement transaction.
    rows = []
    for start in range(0, len(due_ids), 256):
        page = Queue.run_id.in_(due_ids[start : start + 256])
        rows.extend(db.query(Queue).filter(page, intact_approval(db)).all())
    return rows


def _locked_run(db: Session, run_id: str, *, nowait: bool = False) -> AgentRunRecord | None:
    from app.db.models.agent import AgentRunRecord

    return db.query(AgentRunRecord).filter_by(run_id=run_id).with_for_update(nowait=nowait).one_or_none()


def _try_lock_expiry_rows(
    db: Session, record: AgentTaskExecutionRecord, *, has_runs: bool
) -> tuple[bool, AgentRunRecord | None]:
    """A background sweep may defer one busy approval, never a direct decision."""
    from sqlalchemy.exc import OperationalError

    from app.db.models.agent import AgentTaskExecutionRecord
    from app.db.models.task_lifecycle import TaskLifecycleRecord

    try:
        # A failed NOWAIT must release locks already taken for this approval
        # without rolling back other expiries in the claim transaction.
        with db.begin_nested():
            saved = _locked_run(db, record.run_id, nowait=True) if has_runs else None
            db.query(AgentTaskExecutionRecord.run_id).filter_by(
                run_id=record.run_id
            ).with_for_update(nowait=True).one_or_none()
            db.query(TaskLifecycleRecord.task_id).filter_by(
                module="agent", tenant_id=str(record.tenant_id or ""), task_id=record.run_id
            ).with_for_update(nowait=True).one_or_none()
    except OperationalError as exc:
        state = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if exc.connection_invalidated or state != "55P03":
            raise
        return False, None
    return True, saved


def expire_sql_approvals(
    db: Session,
    book: Any,
    current: str,
    *,
    timeout_seconds: float,
    candidate: AgentTaskExecutionRecord | None = None,
) -> bool:
    """Settle elapsed approvals, or fence a late decision if a concurrent write wins."""
    from sqlalchemy import inspect

    from app.application.agent_orchestrator.run_record_mapping import _record_to_run
    from app.application.agent_orchestrator.run_sql_repository import (
        SQLAlchemyAgentRunRepository,
    )
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord

    elapsed = False
    if candidate is None:
        rows = _elapsed_approval_rows(db, current, timeout_seconds)
        if not rows:
            return False
        _begin_poll_write(db)
    else:
        if not (
            db.query(AgentTaskExecutionRecord.run_id)
            .filter(AgentTaskExecutionRecord.run_id == candidate.run_id, intact_approval(db))
            .first()
        ):
            raise TaskLifecycleError("审批队列记录异常，请核对原任务后再审批")
        rows = [candidate]
        _begin_queue_write(db)
    # Standalone queues can precede run storage. Lock run before queue, as
    # approval commits do, and recheck the original clock after acquiring locks.
    has_runs = inspect(db.connection()).has_table(AgentRunRecord.__tablename__)
    background_pg = candidate is None and db.get_bind().dialect.name == "postgresql"
    for record in rows:
        saved = None
        if background_pg:
            acquired, saved = _try_lock_expiry_rows(db, record, has_runs=has_runs)
            if not acquired:
                continue
        scope = ("agent", str(record.tenant_id or ""), str(record.run_id))
        try:
            body = book.get(*scope, strict=True)
        except TaskLifecycleError:
            if candidate is not None:
                raise
            continue
        window = approval_window(body, record.updated_at, current, timeout_seconds, candidate is None)
        if window is None:
            continue
        started, due = window
        if has_runs and not background_pg:
            saved = _locked_run(db, record.run_id)
        parent = _record_to_run(saved, require_object_metadata=True) if saved is not None else None
        action = approval_expiry(
            parent, record, standalone=saved is None, due=due, expiry_scan=candidate is None
        )
        if action == "pending":
            continue
        elapsed = True
        if action == "delegated":
            continue
        previous = str(record.state)
        # SQLite ignores FOR UPDATE. The expired snapshot must win a
        # conditional write before it can reject or replace lifecycle data.
        with db.begin_nested() as expiry:
            snapshot = queue_snapshot(db, record).filter(intact_approval(db))
            if snapshot.update(approval_timeout_fields(current), synchronize_session=False) != 1:
                continue
            if action == "run" and parent is not None:
                updated = approval_timeout_run(parent, record, current, started)
                runs = SQLAlchemyAgentRunRepository(auto_create=False)
                if not runs.save_if_unchanged_in_session(db, updated, parent):
                    expiry.rollback()
                    continue
                if parent.metadata.get("approval_request_db_id"):
                    from app.application.workflow.approval_persistence_writes import (
                        expire_parked_import_approval,
                    )

                    expire_parked_import_approval(db, parent, at=current)
            try:
                body = book.get(*scope, strict=True)
            except TaskLifecycleError:
                if candidate is not None:
                    raise
                expiry.rollback()
                continue
            remember_approval_timeout(body, previous, current)
            book.put(*scope, body)

    return elapsed


class SQLAlchemyTaskExecutionRepository(ExecutionStorage):
    def __init__(
        self,
        *,
        session_factory: Callable[[], Session] | None = None,
        auto_create: bool = True,
        jitter_ratio: float = 0.2,
        approval_timeout_seconds: float = 86400.0,
        rng: random.Random | None = None,
    ) -> None:
        super().__init__(session_factory=session_factory, auto_create=auto_create)
        self._jitter_ratio = jitter_ratio
        self._approval_timeout_seconds = approval_timeout_seconds
        self._rng = rng or random.Random()

    def enqueue(
        self,
        run: AgentRun,
        *,
        requested_by: str = "",
        priority: int = 100,
        idempotency_key: str = "",
        fingerprint: str = "",
    ) -> AgentTaskExecution:
        with self.transaction() as db:
            prior = claim_enqueue_key(SessionBook(db), run, idempotency_key, fingerprint)
            if not prior:
                self.enqueue_in_session(db, run, requested_by=requested_by, priority=priority)
        return cast(AgentTaskExecution, self.get(prior or run.run_id))

    def enqueue_in_session(
        self,
        db: Session,
        run: AgentRun,
        *,
        requested_by: str = "",
        priority: int = 100,
        retryable: bool = False,
        require_new: bool = False,
        _approver: str | None = None,
    ) -> None:
        """Stage queue state in the caller's transaction; never publish it early."""
        now = utc_now_iso()
        from app.db.models.agent import AgentTaskExecutionRecord

        record = db.get(AgentTaskExecutionRecord, run.run_id)
        if record is None and db.get_bind().dialect.name == "postgresql":
            _lock_first_queue_insertion(db, run.run_id)
            record = db.get(AgentTaskExecutionRecord, run.run_id)
        if require_new and record is not None:
            raise TaskLifecycleError("原任务已存在执行队列，不能作为首次入队")
        require_execution_identity(run, record)
        previous = str(record.state) if record is not None else "created"
        if record is not None and record.last_error_code == "input_expired":
            raise TaskLifecycleError("原补答已到期，请重新发起或核对原任务")
        values = enqueue_fields(now, priority, requested_by, previous, retryable, _approver is not None)
        if values is None:
            return
        if record is None:
            record = AgentTaskExecutionRecord(**execution_identity(run), created_at=now, **values)
            db.add(record)
        else:
            # The caller may already have staged an authorized restart. Flush it
            # before fencing the enqueue against a concurrent worker claim.
            db.flush()
            changed = queue_snapshot(db, record).update(values, synchronize_session=False)
            if changed != 1:
                raise TaskLifecycleError("执行队列已变化，不能覆盖当前认领")
            db.refresh(record)
        if (run.intent == "xiaox.runtime" and run.metadata.get("management_dispatch_sha256")
                and not (run.metadata.get("runtime_context") or {}).get("parent_run_id")):
            record.result_notice_pending = True
        if require_new or _approver is not None:
            # Arbitrate the absent row before publishing approval or locking the parent.
            db.flush()
        for field, value in stage_enqueue(SessionBook(db), record, previous, now, _approver).items():
            setattr(record, field, value)

    def get(self, run_id: str) -> AgentTaskExecution | None:
        with self.transaction(read_only=True) as db:
            from app.db.models.agent import AgentTaskExecutionRecord

            record = db.get(AgentTaskExecutionRecord, str(run_id or ""))
            return self._to_model(record) if record is not None else None

    def list_for_run_ids(self, run_ids: list[str]) -> dict[str, AgentTaskExecution]:
        self._ensure_schema()
        wanted = sorted({str(run_id or "") for run_id in run_ids if str(run_id or "")})
        if not wanted:
            return {}
        with self._session_scope(read_only=True) as db:
            # Keep the original session and run ID filter. Only the query shape
            # is cached, never identity-map entities, authorization or data.
            records = db.execute(_queue_record_projection(), {"ids": wanted}).all()
            return projected_execution_records(records)

    def cron_run_ids(
        self, *, task_id: str, user_id: str, tenant_id: str, before: str = ""
    ) -> tuple[list[str], str]:
        """Page only original admissions. Creation order is a cursor, never a time slot."""
        from app.db.models.agent import AgentTaskExecutionRecord as Row

        with self._session_scope(read_only=True) as db:
            query = db.query(Row.run_id, Row.created_at).filter_by(
                task_id=task_id, user_id=user_id, tenant_id=tenant_id
            )
            if before:
                cursor = query.filter(Row.run_id == before).one_or_none()
                if cursor is None:
                    return [], ""
                query = query.filter(
                    or_(
                        Row.created_at < cursor.created_at,
                        and_(Row.created_at == cursor.created_at, Row.run_id < before),
                    )
                )
            rows = query.order_by(Row.created_at.desc(), Row.run_id.desc()).limit(21).all()
            return [row.run_id for row in rows[:20]], rows[19].run_id if len(rows) > 20 else ""

    def enqueue_waiting_approval(
        self,
        run: AgentRun,
        *,
        requested_by: str = "",
        priority: int = 100,
        approver: str = "",
    ) -> AgentTaskExecution:
        """Insert a queued row and park it for approval in one commit.

        Other workers never observe a claimable ``queued`` row. The lifecycle
        history still records ``queued → waiting_approval``.
        """
        with self.transaction() as db:
            self.enqueue_waiting_approval_in_session(
                db, run, requested_by=requested_by, priority=priority, approver=approver
            )
        stored = self.get(run.run_id)
        if stored is None:
            raise RuntimeError("审批队列行未能持久化")
        return stored

    def enqueue_waiting_approval_in_session(
        self,
        db: Session,
        run: AgentRun,
        *,
        requested_by: str = "",
        priority: int = 100,
        approver: str = "",
        require_new: bool = False,
    ) -> None:
        """Park the original run in the caller's admission transaction."""
        self.enqueue_in_session(
            db, run, requested_by=requested_by, priority=priority,
            require_new=require_new, _approver=str(approver or ""),
        )

    def claim(
        self,
        owner_id: str,
        *,
        lease_seconds: float,
        now: str | None = None,
        run_id: str | None = None,
        tenant_id: str | None = None,
    ) -> AgentTaskExecution | None:
        self._ensure_schema()
        current = str(now or utc_now_iso())
        from app.application.agent_orchestrator.subtask_contract_migration import (
            block_unmigrated_candidate,
            defer_queue_candidate,
            migrate_queued_subtasks,
        )

        migration_denials = migrate_queued_subtasks(
            self, run_id=run_id, tenant_id=tenant_id, now=current
        )
        with self._session_scope() as db:
            from sqlalchemy import inspect

            from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord

            has_runs = inspect(db.connection()).has_table(AgentRunRecord.__tablename__)

            eligible = and_(
                claimable_fields(db),
                or_(
                    unleased_queue_row(),
                    and_(
                        AgentTaskExecutionRecord.state.in_(tuple(LEASED_STATES)),
                        AgentTaskExecutionRecord.lease_expires_at.is_not(None),
                        AgentTaskExecutionRecord.lease_expires_at <= current,
                    ),
                ),
            )
            candidate_filter = [AgentTaskExecutionRecord.available_at <= current, eligible]
            wanted = str(run_id or "")
            if wanted:
                candidate_filter.append(AgentTaskExecutionRecord.run_id == wanted)
            if tenant_id is not None:
                candidate_filter.append(AgentTaskExecutionRecord.tenant_id == str(tenant_id))

            query = (
                _queue_history(db, AgentTaskExecutionRecord)
                .filter(*candidate_filter)
                .order_by(
                    AgentTaskExecutionRecord.priority.asc(),
                    AgentTaskExecutionRecord.available_at.asc(),
                    AgentTaskExecutionRecord.created_at.asc(),
                    AgentTaskExecutionRecord.run_id.asc(),
                )
            )
            book = SessionBook(db)
            postgres = db.get_bind().dialect.name == "postgresql"
            if postgres:
                # Preserve approval lock order. Fetch one available queue row at
                # a time so another coordinator can still claim its neighbours.
                self._expire_approvals(db, book, current)
                candidates = _available_claims(db, query)
            else:
                snapshot = query.limit(_CLAIM_WINDOW).all()
                self._expire_approvals(db, book, current)
                if snapshot:
                    if wanted:
                        _begin_queue_write(db)
                    else:
                        _begin_poll_write(db)
                candidates = iter(snapshot)
            for candidate, payload in candidates:
                # Invalid history must not abort an entire poll or erase a
                # possible side effect. Re-read the authoritative receipt after
                # fencing, as before. This snapshot only disqualifies candidates.
                try:
                    SessionBook.decode_body(payload, strict=True)
                except TaskLifecycleError:
                    defer_queue_candidate(
                        db, candidate, current=str(now or utc_now_iso()), reason="invalid_receipt"
                    )
                    continue
                if (
                    candidate.state == "queued"
                    and has_runs
                    and block_unmigrated_candidate(
                        db,
                        self,
                        candidate,
                        book,
                        migration_denials,
                        current=str(now or utc_now_iso()),
                        owner_id=owner_id,
                    )
                ):
                    continue
                # Fence the scanned tenant, task and generation, even when a
                # replacement is already eligible by the same scan time.
                claim = queue_snapshot(db, candidate).filter(*candidate_filter)
                recovered = candidate.state in LEASED_STATES
                previous = str(candidate.state)
                effects: list[Any] = []
                ownership_mismatch = False
                if recovered:
                    # Fence the expired observation before either settling receipts
                    # or failing the row. Another worker may already own a new lease.
                    if claim.update({"updated_at": candidate.updated_at}, synchronize_session=False) != 1:
                        continue
                    from app.application.agent_runtime.verification_budget import observe_queue_time
                    from app.domain.task_lifecycle.queue_time_records import (
                        InvalidQueueTimeRecord,
                    )

                    # A later child can be unreadable after an earlier child was
                    # observed. Roll back only this candidate's timing updates.
                    try:
                        with db.begin_nested():
                            ownership_mismatch = observe_queue_time(db, candidate, now=current)
                    except InvalidQueueTimeRecord:
                        defer_queue_candidate(
                            db,
                            candidate,
                            current=str(now or utc_now_iso()),
                            reason="invalid_queue_time",
                        )
                        continue
                    effects = list(
                        book.get(
                            "agent", str(candidate.tenant_id or ""), str(candidate.run_id)
                        ).get("effects")
                        or []
                    )
                    if effects and has_runs:
                        from app.application.agent_orchestrator.elt_checkpoint_recovery import (
                            checkpoint_step,
                        )
                        from app.application.agent_orchestrator.resume_transaction import (
                            unresolved_effects,
                        )

                        run = _effect_run(db.get(AgentRunRecord, candidate.run_id), candidate)
                        if run is not None:
                            effects = unresolved_effects(db, run, clear_confirmed=True)
                            approved = checkpoint_step(run)
                            if approved is not None and set(effects) <= {approved.step_id}:
                                # Let only the exact native router reconcile. The
                                # stored effect remains open until a final receipt.
                                effects = []
                values, code = claim_fields(
                    AgentTaskExecutionRecord, candidate.execution_count, recovered,
                    bool(effects) or ownership_mismatch, current, owner_id, lease_seconds,
                    lambda: str(now or utc_now_iso()),
                )
                if claim.update(values, synchronize_session=False) != 1:
                    continue
                target = values["state"]
                record = candidate
                if target == "running":
                    db.flush()
                    claimed = db.get(AgentTaskExecutionRecord, candidate.run_id)
                    if claimed is None:
                        continue
                    db.refresh(claimed)
                    record = claimed
                record_queue_event(
                    book, record, values["updated_at"], previous, target, code, str(owner_id or "")
                )
                if target == "running":
                    return self._to_model(record)
        return None

    def heartbeat(
        self,
        run_id: str,
        owner_id: str,
        *,
        execution_count: int,
        lease_seconds: float,
        now: str | None = None,
    ) -> bool:
        if not valid_claim(owner_id, execution_count):
            return False
        with self.transaction() as db:
            from app.db.models.agent import AgentTaskExecutionRecord

            owned = owned_claim(
                db.query(AgentTaskExecutionRecord).filter_by(run_id=str(run_id or "")),
                str(owner_id or ""), execution_count,
            )
            connection = db.connection()
            if connection.dialect.name == "sqlite":
                _begin_poll_write(db)
            elif connection.dialect.name == "postgresql":
                # A locked known claim is retryable (55P03). An absent or
                # superseded claim must return False and stop renewal.
                if owned.with_for_update(nowait=True).one_or_none() is None:
                    return False

            # Connection checkout and writer contention count against the lease.
            current = str(now or utc_now_iso())
            updated = owned.filter(AgentTaskExecutionRecord.lease_expires_at > current).update(
                lease_fields(current, lease_seconds),
                synchronize_session=False,
            )
            return bool(updated == 1)

    def finish(
        self,
        run_id: str,
        owner_id: str,
        state: str,
        *,
        execution_count: int,
        error_code: str = "",
    ) -> AgentTaskExecution | None:
        return self._transition(
            run_id, state, error_code=error_code, owner_id=owner_id, execution_count=execution_count, require_claim=True
        )

    def transition(
        self,
        run_id: str,
        state: str,
        *,
        error_code: str = "",
        expected_run: AgentRun | None = None,
    ) -> AgentTaskExecution | None:
        return self._transition(run_id, state, error_code=error_code, expected_run=expected_run)

    def reconcile_xiaox_receipts(self, run_repository: Any, previous: AgentRun) -> AgentRun | None:
        from app.application.agent_orchestrator.resume_transaction import reconcile_xiaox_receipts

        return reconcile_xiaox_receipts(self, run_repository, previous)

    def park_unclaimed_in_session(self, db: Session, run_id: str) -> None:
        from app.db.models.agent import AgentTaskExecutionRecord

        if can_park_unclaimed_execution(db.get(AgentTaskExecutionRecord, run_id)):
            self._transition(run_id, "paused", error_code="", session=db)

    def _transition(
        self,
        run_id: str,
        state: str,
        *,
        error_code: str,
        session: Session | None = None,
        expected_run: AgentRun | None = None,
        owner_id: str = "",
        require_claim: bool = False,
        execution_count: int | None = None,
        approver: str | None = None,
        approval_actor: str | None = None,
    ) -> AgentTaskExecution | None:
        if require_claim and (not valid_claim(owner_id, execution_count)):
            return None
        if session is None:
            self._ensure_schema()
        with nullcontext(session) if session is not None else self._session_scope() as db:
            from app.db.models.agent import AgentTaskExecutionRecord

            if require_claim:
                # SQLite ignores FOR UPDATE. A renewal between the read and CAS
                # would change updated_at and leave the finished worker running.
                _begin_worker_write(db)
            query = db.query(AgentTaskExecutionRecord).filter_by(run_id=str(run_id or ""))
            # Approval expiry locks run before queue. The conditional transition
            # below fences the approval decision against concurrent queue changes.
            if approval_actor is None:
                query = query.with_for_update()
            existing = query.one_or_none()
            # Time spent waiting for the writer lock counts against this lease.
            now = utc_now_iso()
            if expected_run is not None:
                require_execution_identity(expected_run, existing)
            if existing is None:
                return None
            scoped_cancel = expected_run is not None and state == "cancelled"
            if scoped_cancel and cancellation_preserves_unknown(existing):
                return self._to_model(existing)
            if require_claim and not owns_lease(existing, owner_id, execution_count, now):
                return None
            book = SessionBook(db)
            scope = ("agent", str(existing.tenant_id or ""), str(existing.run_id))
            body = book.get(*scope, strict=approval_actor is not None)
            if approval_actor is not None:
                if existing.state not in APPROVAL_STATES:
                    return None
                if not approval_actor_allowed(body, approval_actor):
                    raise TaskLifecycleError("无权审批该任务")
                if self.expire_approval_if_due_in_session(db, existing, book, now):
                    return None
            requested = queue_transition(str(existing.state), state)
            if requested is None:
                return None
            if not requested:
                return self._to_model(existing)
            if require_claim and requested in WAITING_STATES and body.get("effects"):
                from sqlalchemy import inspect

                from app.application.agent_orchestrator.resume_transaction import (
                    unresolved_effects,
                )
                from app.db.models.agent import AgentRunRecord

                # Keep the existing queue -> run lock order. Standalone queues
                # may not have run storage, and their effects remain unresolved.
                saved = (
                    _locked_run(db, existing.run_id)
                    if inspect(db.connection()).has_table(AgentRunRecord.__tablename__)
                    else None
                )
                persisted = _effect_run(saved, existing)
                if (
                    persisted is not None
                    and persisted.metadata.get("runtime_type") != "xiaox"
                    and dispatched_run_state(persisted)[0] == requested
                ):
                    # Read independently verified original SQL receipts only.
                    # Do not acquire delegated child locks or publish this
                    # reduction before the worker's queue CAS wins below.
                    body["effects"] = unresolved_effects(db, persisted, clear_confirmed=False)
            values = execution_update(
                existing, body, requested, error_code, now,
                jitter_ratio=self._jitter_ratio, rng=self._rng, approver=approver,
            )
            query = queue_snapshot(db, existing)
            if approval_actor is not None:
                query = query.filter(intact_approval(db))
            if require_claim:
                query = owned_claim(query, str(owner_id or ""), execution_count).filter(
                    AgentTaskExecutionRecord.lease_expires_at > now
                )
            columns = {getattr(AgentTaskExecutionRecord, k): v for k, v in values.items()}
            if query.update(columns, synchronize_session=False) != 1:
                if scoped_cancel:
                    raise ExecutionControlConflict("执行回执已变化，请刷新后核对原任务")
                return None
            from app.application.agent_runtime.verification_budget import observe_queue_time

            if observe_queue_time(db, existing, now=now, finished=require_claim):
                raise ValueError("queue activity child ownership changed")
            # The lifecycle and open-effect log belong to the winning transition.
            # A rejected/expired worker must not publish lifecycle history or
            # erase the replacement worker's unresolved business effects.
            # A stale owner must not clear receipts even when its row CAS fails.
            book.put(*scope, body)
            if session is not None:
                db.refresh(existing)
                return self._to_model(existing)
        return self.get(run_id)

    def mark_open_effect(
        self, run_id: str, effect_id: str = "dispatch", *, owner_id: str, execution_count: int
    ) -> bool:
        if not valid_claim(owner_id, execution_count):
            return False
        with self.transaction() as db:
            from app.db.models.agent import AgentTaskExecutionRecord

            # Verify ownership before reading history. Waiting for either row
            # consumes the lease; fence the effect with a fresh clock afterwards.
            _begin_worker_write(db)
            query = owned_claim(
                db.query(AgentTaskExecutionRecord).filter_by(run_id=str(run_id or "")),
                owner_id, execution_count,
            )
            record = query.with_for_update().one_or_none()
            if (
                record is None
                or not record.lease_expires_at
                or record.lease_expires_at <= utc_now_iso()
            ):
                return False
            book = SessionBook(db)
            body = book.decode_body(_locked_receipt(db, record).scalar())
            now = utc_now_iso()
            if (
                query.filter(AgentTaskExecutionRecord.lease_expires_at > now).update(
                    {AgentTaskExecutionRecord.updated_at: now}, synchronize_session=False
                )
                != 1
            ):
                return False
            record_open_effect(body, effect_id)
            book.put("agent", str(record.tenant_id or ""), str(record.run_id), body)
            return True

    def request_approval(self, run_id: str, approver: str) -> AgentTaskExecution | None:
        return self._transition(
            run_id,
            "waiting_approval",
            error_code="approval_requested",
            approver=str(approver or ""),
        )

    def resolve_approval(self, run_id: str, decision: str, actor: str) -> AgentTaskExecution | None:
        target, code = approval_outcome(decision)
        return self._transition(run_id, target, error_code=code, approval_actor=actor)

    def lifecycle(self, run_id: str) -> dict[str, Any]:
        with self.transaction() as db:
            from app.db.models.agent import AgentTaskExecutionRecord

            record = db.get(AgentTaskExecutionRecord, str(run_id or ""))
            tenant = str(record.tenant_id or "") if record is not None else ""
            strict = record is not None and record.state in (*APPROVAL_STATES, "paused", "blocked")
            return SessionBook(db).get("agent", tenant, str(run_id or ""), strict=strict)

    def expire_approval_if_due_in_session(
        self, db: Session, record: AgentTaskExecutionRecord | None, book: Any, current: str
    ) -> bool:
        if record is None:
            return False
        if record.state in APPROVAL_STATES:
            return expire_sql_approvals(
                db, book, current, timeout_seconds=self._approval_timeout_seconds, candidate=record
            )
        # Older suspended runs may still carry a review window. Keep their
        # existing pause or block, while refusing an overdue approval.
        if record.state in {"paused", "blocked"}:
            body = book.get("agent", str(record.tenant_id or ""), str(record.run_id), strict=True)
            window = approval_window(body, record.updated_at, current, self._approval_timeout_seconds, False)
            return window is not None and window[1]
        return False

    def _expire_approvals(self, db: Session, book: Any, current: str) -> None:
        expire_sql_approvals(db, book, current, timeout_seconds=self._approval_timeout_seconds)

    def clear(self) -> None:
        with self.transaction() as db:
            from app.application.agent_orchestrator.catalog_authority_retention import (
                catalog_retention,
                lock_catalog_cleanup,
            )
            from app.db.models.agent import AgentTaskExecutionRecord

            lock_catalog_cleanup(db)
            retained = catalog_retention(db)
            db.query(AgentTaskExecutionRecord).filter(
                AgentTaskExecutionRecord.run_id.not_in(retained.run_ids)
            ).delete(synchronize_session=False)

    def _rollback_failed(self, db: Session, read_only: bool, error: BaseException) -> None:
        if not read_only and isinstance(error, RECOVERABLE_ERRORS):
            db.rollback()

    _to_model = staticmethod(record_to_execution)


__all__ = ["SQLAlchemyTaskExecutionRepository"]
