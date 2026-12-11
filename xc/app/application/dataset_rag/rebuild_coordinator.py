"""Durable rebuild admission, worker ownership, and completion fencing."""

from __future__ import annotations

import copy
import logging
import math
import threading
import uuid
from collections.abc import Callable
from threading import Thread
from typing import Any

from app.application.dataset_rag.access_policy import (
    DATASET_READ_PERMISSION,
    DATASET_WRITE_PERMISSION,
    _coerce_access_context,
    _ensure_dataset_permission,
    _ensure_tenant_allowed,
    _resolve_tenant_for_access,
)
from app.application.dataset_rag.models import (
    DatasetAccessContext,
    DatasetRebuildJob,
    _clean_key,
    _DatasetState,
    _utc_now_iso,
)
from app.application.dataset_rag.repository import DatasetRepository
from app.application.dataset_rag.retrieval_policy import _metadata_matches
from app.application.dataset_rag.vector_index import VectorIndexService, _embedding_metadata
from app.domain.app_pure.dataset_rag_queue import owner_alive, owner_id
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

REBUILD_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
logger = logging.getLogger(__name__)


def capture_agent_rebuild(step: Any, context: dict[str, Any]) -> dict[str, Any]:
    """Freeze existing job identities before an admission or cancellation."""
    from app.application.dataset_rag.document_lifecycle import agent_ingest_read_repository
    from app.infrastructure.auth.agent_mod_scope import agent_dataset_access_context

    try:
        access = agent_dataset_access_context(context)
        dataset = _clean_key(str(step.params.get("dataset_id") or ""), default="default")
        tenant, denied = _resolve_tenant_for_access(
            access,
            str(step.params.get("tenant_id") or ""),
            required_permission=DATASET_READ_PERMISSION,
            default_without_context="",
            dataset_id=dataset,
        )
        if denied:
            return {}
        state = agent_ingest_read_repository().read_rebuild_state(dataset)
        if state is None:
            return {}
        jobs = {key: job.to_dict() for key, job in state.rebuild_jobs.items()}
        return {
            "dataset_id": dataset,
            "tenant_id": tenant,
            "job_ids": sorted(jobs),
            "original_job": jobs.get(str(step.params.get("job_id") or "")),
        }
    except RECOVERABLE_ERRORS:
        return {}


def verify_agent_rebuild(
    step: Any, call: Any, output: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any]:
    """Observe the original persisted job; never start workers or rebuild an index."""
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash
    from app.application.agent_orchestrator.tool_permission import (
        _fingerprint,
        _reread_claim,
        idempotency_scope_key,
    )
    from app.application.agent_orchestrator.verification_readback import _report
    from app.application.dataset_rag.document_lifecycle import agent_ingest_read_repository
    from app.infrastructure.auth.agent_mod_scope import agent_dataset_access_context

    source = "dataset_rebuild_store"
    access = agent_dataset_access_context(context)
    dataset = _clean_key(str(step.params.get("dataset_id") or ""), default="default")
    if _ensure_dataset_permission(access, DATASET_READ_PERMISSION, dataset_id=dataset):
        return _report("inconclusive", "result_read_permission_unavailable", source)
    key = idempotency_scope_key(context, step.tool_id, step.action, step.params)
    receipt = _reread_claim(key, durable_read_only=True)
    if receipt is None or receipt.get("inflight") or not isinstance(receipt.get("output"), dict):
        return _report("inconclusive", "result_receipt_unavailable", source)
    if receipt.get("fingerprint") != _fingerprint(step.params, context) or canonical_hash(
        receipt["output"]
    ) != canonical_hash(output):
        return _report("failed", "result_receipt_mismatch", source)
    contract = call.metadata.get("verification_contract") or {}
    repository = agent_ingest_read_repository()
    if canonical_hash(str(repository.storage_path)) != contract.get("dataset_store_sha256"):
        return _report("failed", "result_scope_mismatch", source)
    baseline = contract.get("rebuild_baseline") or {}
    returned = output.get("job")
    if not isinstance(returned, dict) or not isinstance(returned.get("job_id"), str):
        return _report("failed", "result_rebuild_identity_mismatch", source)
    job_id = returned["job_id"]
    if baseline.get("dataset_id") != dataset or not isinstance(baseline.get("job_ids"), list):
        return _report("inconclusive", "result_rebuild_baseline_unavailable", source)
    state = repository.read_rebuild_state(dataset)
    job = state.rebuild_jobs.get(job_id) if state is not None else None
    if job is None:
        return _report("inconclusive", "result_rebuild_job_unavailable", source)
    actual = job.to_dict()
    if (
        job.tenant_id != baseline.get("tenant_id")
        or _ensure_tenant_allowed(access, job.tenant_id, dataset_id=dataset, operation="verify")
        or any(
            returned.get(field) != actual[field]
            for field in (
                "job_id",
                "dataset_id",
                "tenant_id",
                "created_at",
                "metadata_filter",
                "max_attempts",
            )
        )
    ):
        return _report("failed", "result_rebuild_identity_mismatch", source)
    admission = False
    if step.action == "rebuild_index":
        if job_id in baseline["job_ids"] or job.metadata_filter != dict(
            step.params.get("metadata_filter") or {}
        ):
            return _report("failed", "result_rebuild_identity_mismatch", source)
        admission = returned.get("status") in {"queued", "running"}
        if not admission and (
            returned.get("status") != "completed"
            or job.status != "completed"
            or not job.completed_at
            or job.attempt_count < 1
            or any(returned.get(field) != value for field, value in actual.items())
        ):
            return _report("failed", "result_rebuild_state_mismatch", source)
    else:
        original = baseline.get("original_job")
        if (
            step.action != "cancel_rebuild"
            or job_id != step.params.get("job_id")
            or not isinstance(original, dict)
            or any(
                original.get(field) != actual[field]
                for field in (
                    "job_id",
                    "dataset_id",
                    "tenant_id",
                    "created_at",
                    "metadata_filter",
                    "max_attempts",
                )
            )
            or returned.get("status") != "cancelled"
            or job.status != "cancelled"
            or not job.cancelled_at
        ):
            return _report("failed", "result_rebuild_state_mismatch", source)
    return _report(
        "verified",
        "result_verified",
        source,
        dataset_id=dataset,
        task_id=job_id,
        tenant_id=job.tenant_id,
        current_child_status=job.status,
        scope="task_admission" if admission else "rebuild_job_state",
        admission_verified=admission,
        business_effect_verified=not admission,
        job_sha256=canonical_hash(actual),
        receipt_sha256=canonical_hash(receipt["output"]),
    )


def _empty_rebuild_queue_summary(
    max_concurrent_jobs: int, *, worker_enabled: bool
) -> dict[str, Any]:
    return {
        "max_concurrent_jobs": max_concurrent_jobs,
        "worker_enabled": worker_enabled,
        "queued": 0,
        "running": 0,
        "completed": 0,
        "failed": 0,
        "cancelled": 0,
        "next_job_id": "",
        "running_job_ids": [],
    }


def _recover_rebuild_jobs_locked(state: _DatasetState) -> bool:
    recovered = False
    for job in state.rebuild_jobs.values():
        if job.status == "running" and (not owner_alive(job.worker_id)):
            now = _utc_now_iso()
            job.status = "queued"
            job.error = "requeued after service restart"
            job.worker_id = ""
            job.queued_at = now
            job.updated_at = now
            recovered = True
    return recovered


def _rebuild_job_queue_positions_locked(
    state: _DatasetState, jobs: list[DatasetRebuildJob]
) -> dict[str, int]:
    """Project requested positions once from the caller's locked dataset snapshot."""
    pending = {job.job_id for job in jobs if job.status == "queued"}
    if not pending:
        return {}
    queued = [item for item in state.rebuild_jobs.values() if item.status == "queued"]
    queued.sort(key=lambda item: (item.queued_at or item.created_at, item.job_id))
    positions: dict[str, int] = {}
    for index, item in enumerate(queued, start=1):
        if item.job_id in pending:
            positions[item.job_id] = index
            pending.remove(item.job_id)
            if not pending:
                break
    return positions


def _rebuild_job_queue_position_locked(state: _DatasetState, job: DatasetRebuildJob) -> int:
    return _rebuild_job_queue_positions_locked(state, [job]).get(job.job_id, 0)


def read_rebuild_job(
    repository: DatasetRepository,
    dataset_id: str,
    job_id: str,
    *,
    max_concurrent_jobs: int,
    access_context: DatasetAccessContext | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read one committed generation without constructing workers or repairing state."""
    dataset_key = _clean_key(dataset_id, default="default")
    context = _coerce_access_context(access_context)
    denied = _ensure_dataset_permission(context, DATASET_READ_PERMISSION, dataset_id=dataset_key)
    if denied is not None:
        return denied
    try:
        state = repository.read_rebuild_state(dataset_key)
    except (OSError, ValueError, TypeError, OverflowError):
        return {
            "success": False,
            "dataset_id": dataset_key,
            "job_id": job_id,
            "error_code": "dataset_rebuild_readback_unavailable",
            "message": "rebuild status snapshot unavailable",
        }
    job = state.rebuild_jobs.get(job_id) if state is not None else None
    if state is None or job is None:
        return {
            "success": False,
            "dataset_id": dataset_key,
            "job_id": job_id,
            "message": "rebuild job not found",
        }
    denied = _ensure_tenant_allowed(
        context, job.tenant_id, dataset_id=dataset_key, operation="get_rebuild_job"
    )
    if denied is not None:
        denied["job_id"] = job_id
        return denied
    return {
        "success": True,
        "dataset_id": dataset_key,
        "job": dict(
            job.to_dict(),
            queue_position=_rebuild_job_queue_position_locked(state, job),
            max_concurrent_jobs=max_concurrent_jobs,
        ),
    }


class RebuildCoordinator:
    """Admit durable rebuild jobs, claim capacity, and fence worker completion."""

    def __init__(
        self,
        *,
        repository: DatasetRepository,
        vector: VectorIndexService,
        renumber: Callable[[_DatasetState], None],
        max_concurrent_jobs: int,
        workers_enabled: bool,
    ) -> None:
        self._repository = repository
        self._vector = vector
        self._renumber_chunks = renumber
        self.owner = owner_id()
        self.shutdown = False
        self.threads: set[Thread] = set()
        self._failure_lock = threading.Lock()
        self._unsettled_failures: dict[tuple[str, str], tuple[int | None, str]] = {}
        self.max_concurrent_jobs = max_concurrent_jobs
        self.workers_enabled = workers_enabled

    def start_rebuild_index(
        self,
        *,
        dataset_id: str,
        tenant_id: str = "",
        metadata_filter: dict[str, Any] | None = None,
        background: bool = True,
        max_attempts: int = 1,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dataset_key = _clean_key(dataset_id, default="default")
        tenant_key, denied = _resolve_tenant_for_access(
            access_context,
            tenant_id,
            required_permission=DATASET_WRITE_PERMISSION,
            default_without_context="",
            dataset_id=dataset_key,
        )
        if denied is not None:
            return denied
        job = DatasetRebuildJob(
            job_id=f"rag_rebuild_{uuid.uuid4().hex[:12]}",
            dataset_id=dataset_key,
            tenant_id=tenant_key,
            metadata_filter=dict(metadata_filter or {}),
            max_attempts=max(1, min(int(max_attempts or 1), 5)),
        )
        starts: list[tuple[str, str]] = []
        with self._repository.lock:
            state = self._repository.datasets.get(dataset_key)
            if state is None:
                return {"success": False, "dataset_id": dataset_key, "message": "dataset not found"}
            state.rebuild_jobs[job.job_id] = job
            if background and self.workers_enabled:
                starts = self._claim_next_rebuild_jobs_locked()
            elif not background and self._available_capacity_locked() > 0:
                self._mark_running_locked(job)
            self._repository._persist_locked()
            job_payload = self._rebuild_job_to_dict_locked(state, job)
        if background:
            self._start_rebuild_threads(starts)
            if starts:
                readback = self.get_rebuild_job(dataset_key, job.job_id)
                if readback.get("success") is not True:
                    return {**readback, "background": True}
                job_payload = readback["job"]
            return {
                "success": job_payload["status"] in {"queued", "running", "completed"},
                "job": job_payload,
                "background": True,
            }
        if job_payload["status"] == "running":
            self._run_rebuild_job(dataset_key, job.job_id, claimed=True)
        readback = self.get_rebuild_job(dataset_key, job.job_id)
        job_payload = readback.get("job", job_payload)
        success = readback.get("success") is True and job_payload["status"] == "completed"
        return {
            "success": success,
            "job": job_payload,
            "background": False,
            **({} if success else {"error_code": "dataset_rebuild_not_completed"}),
        }

    def cancel_rebuild_job(
        self,
        dataset_id: str,
        job_id: str,
        *,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dataset_key = _clean_key(dataset_id, default="default")
        context = _coerce_access_context(access_context)
        denied = _ensure_dataset_permission(
            context, DATASET_WRITE_PERMISSION, dataset_id=dataset_key
        )
        if denied is not None:
            return denied
        with self._repository.lock:
            state = self._repository.datasets.get(dataset_key)
            job = state.rebuild_jobs.get(job_id) if state is not None else None
            if job is None:
                return {
                    "success": False,
                    "dataset_id": dataset_key,
                    "job_id": job_id,
                    "message": "rebuild job not found",
                }
            if state is None:
                return {"success": False, "dataset_id": dataset_key, "message": "dataset not found"}
            denied = _ensure_tenant_allowed(
                context, job.tenant_id, dataset_id=dataset_key, operation="cancel_rebuild_job"
            )
            if denied is not None:
                denied["job_id"] = job_id
                return denied
            if job.status in REBUILD_TERMINAL_STATUSES:
                return {
                    "success": True,
                    "dataset_id": dataset_key,
                    "job": self._rebuild_job_to_dict_locked(state, job),
                    "message": f"rebuild job already {job.status}",
                }
            if job.status != "queued":
                return {
                    "success": False,
                    "dataset_id": dataset_key,
                    "job_id": job_id,
                    "error_code": "dataset_rebuild_cancel_failed",
                    "message": "only queued rebuild jobs can be cancelled",
                    "job": self._rebuild_job_to_dict_locked(state, job),
                }
            now = _utc_now_iso()
            job.status = "cancelled"
            job.cancelled_at = now
            job.completed_at = now
            job.updated_at = now
            self._repository._persist_locked()
            return {
                "success": True,
                "dataset_id": dataset_key,
                "job": self._rebuild_job_to_dict_locked(state, job),
            }

    def drain_rebuild_queue(self, *, max_jobs: int | None = None) -> dict[str, Any]:
        drained: list[dict[str, Any]] = []
        limit = max_jobs if max_jobs is not None else 1000
        while len(drained) < max(0, int(limit)):
            with self._repository.lock:
                next_job = self._claim_next_rebuild_jobs_locked(limit=1)
                self._repository._persist_locked()
            if not next_job:
                break
            dataset_id, job_id = next_job[0]
            self._run_rebuild_job(dataset_id, job_id, claimed=True, schedule_next=False)
            job_status = self.get_rebuild_job(dataset_id, job_id)
            if isinstance(job_status.get("job"), dict):
                drained.append(job_status["job"])
        return {"success": True, "drained_count": len(drained), "jobs": drained}

    def get_rebuild_job(
        self,
        dataset_id: str,
        job_id: str,
        *,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return read_rebuild_job(
            self._repository,
            dataset_id,
            job_id,
            max_concurrent_jobs=self.max_concurrent_jobs,
            access_context=access_context,
        )

    def _schedule_rebuild_jobs(self) -> None:
        if self.shutdown:
            return
        self._reconcile_unsettled_failures()
        if not self.workers_enabled:
            return
        with self._repository.lock:
            starts = self._claim_next_rebuild_jobs_locked()
            if starts:
                self._repository._persist_locked()
        self._start_rebuild_threads(starts)

    def _available_capacity_locked(self) -> int:
        running = sum(
            1
            for state in self._repository.datasets.values()
            for job in state.rebuild_jobs.values()
            if job.status == "running"
        )
        return max(0, self.max_concurrent_jobs - running)

    def _mark_running_locked(self, job: DatasetRebuildJob) -> None:
        now = _utc_now_iso()
        job.status = "running"
        job.started_at = job.started_at or now
        job.updated_at = now
        job.attempt_count += 1
        job.worker_id = self.owner

    def _claim_next_rebuild_jobs_locked(self, *, limit: int | None = None) -> list[tuple[str, str]]:
        capacity = self._available_capacity_locked()
        if limit is not None:
            capacity = min(capacity, max(0, int(limit)))
        if capacity <= 0:
            return []
        queued: list[tuple[str, DatasetRebuildJob]] = []
        for dataset_id, state in sorted(self._repository.datasets.items()):
            for job in state.rebuild_jobs.values():
                if job.status == "queued":
                    queued.append((dataset_id, job))
        queued.sort(key=lambda item: (item[1].queued_at or item[1].created_at, item[1].job_id))
        starts: list[tuple[str, str]] = []
        for dataset_id, job in queued[:capacity]:
            self._mark_running_locked(job)
            starts.append((dataset_id, job.job_id))
        return starts

    def _settle_failed_claim(
        self, dataset_id: str, job_id: str, attempt: int | None, error: str
    ) -> None:
        with self._repository.lock:
            state = self._repository.datasets.get(dataset_id)
            job = state.rebuild_jobs.get(job_id) if state is not None else None
            if (
                job is None
                or job.status != "running"
                or job.worker_id != self.owner
                or (attempt is not None and job.attempt_count != attempt)
                or self.shutdown
            ):
                return
            now = _utc_now_iso()
            if job.attempt_count < max(1, int(job.max_attempts or 1)):
                job.status = "queued"
                job.queued_at = now
            else:
                job.status = "failed"
                job.completed_at = now
            job.worker_id = ""
            job.error = error
            job.updated_at = now
            self._repository._persist_locked()

    def _record_failed_claim(
        self, dataset_id: str, job_id: str, attempt: int | None, error: str
    ) -> None:
        try:
            self._settle_failed_claim(dataset_id, job_id, attempt, error)
        except BOUNDARY_ERRORS:
            logger.exception("dataset rebuild failure receipt unavailable")
            with self._failure_lock:
                self._unsettled_failures[(dataset_id, job_id)] = (attempt, error)

    def _reconcile_unsettled_failures(self) -> None:
        with self._failure_lock:
            pending = list(self._unsettled_failures.items())
        for (dataset_id, job_id), (attempt, error) in pending:
            try:
                self._settle_failed_claim(dataset_id, job_id, attempt, error)
            except BOUNDARY_ERRORS:
                logger.warning("dataset rebuild failure receipt still unavailable", exc_info=True)
                continue
            with self._failure_lock:
                if self._unsettled_failures.get((dataset_id, job_id)) == (attempt, error):
                    self._unsettled_failures.pop((dataset_id, job_id), None)

    def _start_rebuild_threads(self, starts: list[tuple[str, str]]) -> None:
        for dataset_id, job_id in starts:
            thread = None
            attempt = None
            try:
                with self._repository.lock:
                    state = self._repository.datasets.get(dataset_id)
                    job = state.rebuild_jobs.get(job_id) if state is not None else None
                    if job is None or job.status != "running" or job.worker_id != self.owner:
                        continue
                    attempt = job.attempt_count
                thread = threading.Thread(
                    target=self._run_rebuild_job,
                    kwargs={"dataset_id": dataset_id, "job_id": job_id, "claimed": True},
                    daemon=True,
                )
                self.threads.add(thread)
                thread.start()
            except BOUNDARY_ERRORS as exc:
                if thread is not None:
                    self.threads.discard(thread)
                logger.exception("dataset rebuild worker could not start")
                self._record_failed_claim(dataset_id, job_id, attempt, str(exc))

    def _run_rebuild_job(
        self, dataset_id: str, job_id: str, *, claimed: bool = False, schedule_next: bool = True
    ) -> None:
        attempt = None
        owned = claimed
        try:
            with self._repository.lock:
                state = self._repository.datasets.get(dataset_id)
                job = state.rebuild_jobs.get(job_id) if state is not None else None
                if state is None or job is None or self.shutdown:
                    return
                if claimed:
                    if job.status != "running" or job.worker_id != self.owner:
                        return
                else:
                    if job.status != "queued" or self._available_capacity_locked() <= 0:
                        return
                    self._mark_running_locked(job)
                    owned = True
                    attempt = job.attempt_count
                    self._repository._persist_locked()
                attempt = job.attempt_count
                work = [
                    (
                        (chunk.metadata or {}).get("document_id"),
                        (chunk.metadata or {}).get("tenant_id"),
                        chunk.chunk_index,
                        chunk.text,
                    )
                    for chunk in state.chunks
                    if (
                        not job.tenant_id
                        or str((chunk.metadata or {}).get("tenant_id") or "") == job.tenant_id
                    )
                    and (not job.metadata_filter or _metadata_matches(chunk, job.metadata_filter))
                ]
            vectors = {key: _embedding_metadata(self._vector.embedder, key[3]) for key in work}
            dimensions: set[int] = set()
            for metadata in vectors.values():
                values = metadata.get("_embedding")
                if not isinstance(values, list) or not values or not all(
                    math.isfinite(value) for value in values
                ):
                    raise ValueError("dataset rebuild embedding unavailable or invalid")
                dimensions.add(len(values))
            if len(dimensions) > 1:
                raise ValueError("dataset rebuild embedding dimensions changed")
            with self._repository.lock:
                state = self._repository.datasets[dataset_id]
                job = state.rebuild_jobs[job_id]
                if (
                    job.status != "running"
                    or job.worker_id != self.owner
                    or job.attempt_count != attempt
                    or self.shutdown
                ):
                    return
                staged = copy.copy(state)
                staged.chunks = [copy.copy(chunk) for chunk in state.chunks]
                staged.index = dict(state.index)
                matched_document_ids: set[str] = set()
                rebuilt_chunks = 0
                current_work = []
                for chunk in staged.chunks:
                    if (
                        job.tenant_id
                        and str((chunk.metadata or {}).get("tenant_id") or "") != job.tenant_id
                    ) or (job.metadata_filter and not _metadata_matches(chunk, job.metadata_filter)):
                        continue
                    key = (
                        (chunk.metadata or {}).get("document_id"),
                        (chunk.metadata or {}).get("tenant_id"),
                        chunk.chunk_index,
                        chunk.text,
                    )
                    current_work.append(key)
                    if key not in vectors:
                        continue
                    metadata = dict(chunk.metadata or {})
                    metadata.pop("_embedding", None)
                    metadata.pop("_embedding_fingerprint", None)
                    metadata.update(vectors[key])
                    chunk.metadata = metadata
                    rebuilt_chunks += 1
                    document_id = str(metadata.get("document_id") or "")
                    if document_id:
                        matched_document_ids.add(document_id)
                if current_work != work:
                    raise ValueError("dataset changed during rebuild; retry the original job")
                self._renumber_chunks(staged)
                self._vector._sync_vector_index_locked(staged)
                self._vector._refresh_index_metadata(staged)
                if self._vector.backend is not None:
                    expected = self._vector._expected_projection_chunks(staged)
                    if (
                        staged.index.get("vector_backend_sync_status") != "synced"
                        or staged.index.get("vector_backend_synced_chunks") != expected
                        or staged.index.get("vector_backend_chunk_count") != expected
                        or (expected and not staged.index.get("vector_backend", {}).get("index_exists"))
                    ):
                        self._vector._sync_vector_index_locked(state)
                        raise ValueError("dataset rebuild vector index sync unverified")
                state.chunks = staged.chunks
                state.chunks_by_document = staged.chunks_by_document
                state.index = staged.index
                job.status = "completed"
                job.error = ""
                job.document_count = len(matched_document_ids)
                job.chunk_count = rebuilt_chunks
                now = _utc_now_iso()
                job.completed_at = now
                job.updated_at = now
                self._repository._persist_locked()
        except BOUNDARY_ERRORS as exc:
            logger.exception("dataset rebuild worker failed")
            if owned:
                self._record_failed_claim(dataset_id, job_id, attempt, str(exc))
        finally:
            self.threads.discard(threading.current_thread())
            if schedule_next:
                self._schedule_rebuild_jobs()

    def _rebuild_job_to_dict_locked(
        self, state: _DatasetState, job: DatasetRebuildJob, *, queue_position: int | None = None
    ) -> dict[str, Any]:
        payload = job.to_dict()
        payload["queue_position"] = (
            _rebuild_job_queue_position_locked(state, job)
            if queue_position is None
            else queue_position
        )
        payload["max_concurrent_jobs"] = self.max_concurrent_jobs
        return payload

    def _rebuild_jobs_to_dict_locked(
        self, state: _DatasetState, jobs: list[DatasetRebuildJob]
    ) -> list[dict[str, Any]]:
        positions = _rebuild_job_queue_positions_locked(state, jobs)
        return [
            self._rebuild_job_to_dict_locked(
                state,
                job,
                queue_position=positions.get(job.job_id, 0) if job.status == "queued" else 0,
            )
            for job in jobs
        ]

    def _rebuild_queue_summary_locked(
        self, state: _DatasetState, *, tenant_id_filter: str = ""
    ) -> dict[str, Any]:
        jobs = [
            job
            for job in state.rebuild_jobs.values()
            if not tenant_id_filter or job.tenant_id == tenant_id_filter
        ]
        counts = {"queued": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for job in jobs:
            if job.status in counts:
                counts[job.status] += 1
        queued = sorted(
            (job for job in jobs if job.status == "queued"),
            key=lambda item: (item.queued_at or item.created_at, item.job_id),
        )
        running = sorted(
            (job for job in jobs if job.status == "running"),
            key=lambda item: (item.started_at or item.updated_at, item.job_id),
        )
        return {
            "max_concurrent_jobs": self.max_concurrent_jobs,
            "worker_enabled": self.workers_enabled,
            "queued": counts["queued"],
            "running": counts["running"],
            "completed": counts["completed"],
            "failed": counts["failed"],
            "cancelled": counts["cancelled"],
            "next_job_id": queued[0].job_id if queued else "",
            "running_job_ids": [job.job_id for job in running],
        }
