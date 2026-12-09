"""Dataset persistence, projections and rebuild runtime used by the public application API."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from threading import Thread
from typing import Any

from app.application.dataset_rag.document_parser import DocumentParser
from app.application.dataset_rag.models import (
    DatasetRebuildJob,
    _DatasetState,
    _document_text_locked,
    _renumber_chunks,
    _resolve_document_for_version,
    _resolve_document_version,
)
from app.application.dataset_rag.rebuild_coordinator import (
    RebuildCoordinator,
    _rebuild_job_queue_position_locked,
    _recover_rebuild_jobs_locked,
)
from app.application.dataset_rag.repository import DatasetRepository
from app.application.dataset_rag.vector_index import VectorIndexService, _chunks_source_digest
from app.domain.app_pure.dataset_rag_queue import DatasetStateLock, configured_store_path
from app.infrastructure.rag import RetrievedChunk, SemanticChunker
from app.infrastructure.rag.dataset_vector_index import (
    DatasetVectorIndexBackend,
    default_dataset_vector_index_path,
)
from app.utils.path_io.path_utils import get_app_data_dir


def _default_storage_path(configured: str | None = None) -> Path:
    if configured is None:
        configured = configured_store_path()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(get_app_data_dir(create=False)).resolve() / "dataset_rag" / "datasets.json"


def _resolve_max_concurrent_rebuild_jobs(configured: int | None) -> int:
    if configured is not None:
        return max(1, min(int(configured), 8))
    raw = os.environ.get("DATASET_RAG_REBUILD_MAX_CONCURRENT", "").strip()
    if not raw:
        raw = os.environ.get("XCAGI_DATASET_RAG_REBUILD_MAX_CONCURRENT", "").strip()
    if raw.isdigit():
        return max(1, min(int(raw), 8))
    return 1


def build_vector_backend(
    *,
    backend_name: str | None,
    storage_path: Path,
    vector_index_path: str | Path | None,
    sqlite_index: Callable[..., DatasetVectorIndexBackend],
    pg_index: Callable[..., DatasetVectorIndexBackend],
) -> DatasetVectorIndexBackend | None:
    configured = (
        backend_name
        if backend_name is not None
        else os.environ.get("DATASET_RAG_VECTOR_BACKEND")
        or os.environ.get("XCAGI_DATASET_RAG_VECTOR_BACKEND")
        or "sqlite"
    )
    name = str(configured or "").strip().lower()
    if name in {"", "none", "disabled", "off", "json", "memory"}:
        return None
    if name in {"sqlite", "sqlite_vector"}:
        path = (
            Path(vector_index_path).expanduser().resolve()
            if vector_index_path is not None
            else default_dataset_vector_index_path(storage_path)
        )
        return sqlite_index(path)
    if name in {"pgvector", "postgres", "postgresql"}:
        database_url = (
            os.environ.get("DATASET_RAG_PGVECTOR_DATABASE_URL")
            or os.environ.get("XCAGI_DATASET_RAG_PGVECTOR_DATABASE_URL")
            or os.environ.get("PGVECTOR_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or ""
        ).strip()
        dimension_raw = (
            os.environ.get("DATASET_RAG_PGVECTOR_DIMENSION")
            or os.environ.get("XCAGI_DATASET_RAG_PGVECTOR_DIMENSION")
            or "256"
        )
        try:
            dimension = int(dimension_raw)
        except (TypeError, ValueError):
            dimension = 256
        return pg_index(database_url, dimension=dimension)
    raise ValueError(f"unsupported dataset vector backend: {configured}")


class DatasetStorageRuntime:
    """Own the dataset store, parser, vector projection, and rebuild workers."""

    def __init__(
        self,
        *,
        storage_path: Path,
        parser: DocumentParser,
        vector: VectorIndexService,
        queue_only: bool,
        max_concurrent_jobs: int,
        workers_enabled: bool,
    ) -> None:
        self._parser = parser
        self._vector = vector
        self._rebuild_queue_only = queue_only
        self._repository = DatasetRepository(
            storage_path, prepare_loaded_state=self._prepare_loaded_state
        )
        self._rebuild = RebuildCoordinator(
            repository=self._repository,
            vector=self._vector,
            renumber=lambda state: self._renumber_chunks(state),
            max_concurrent_jobs=max_concurrent_jobs,
            workers_enabled=workers_enabled,
        )

    def _prepare_loaded_state(self, state: _DatasetState) -> None:
        from app.application.dataset_rag.vector_index import backfill_missing_embeddings

        recovered_jobs = _recover_rebuild_jobs_locked(state)
        if self._rebuild_queue_only:
            state.chunks_by_document = None
            if recovered_jobs:
                state.index["_persist_after_load"] = True
            return
        # A queued rebuild must claim and persist ownership before model IO.
        # Rehydration runs under the repository lock; probing the embedder here
        # would block the host before the queued job can become running.
        rebuilding = any(job.status in {"queued", "running"} for job in state.rebuild_jobs.values())
        # Preserve the committed vectors until the owned rebuild validates a replacement.
        dirty = False if rebuilding else backfill_missing_embeddings(self._vector.embedder, state)
        self._renumber_chunks(state)
        # Rewriting the whole vector store on every rehydration costs seconds for
        # a few thousand chunks and blocks every knowledge reader. Only project it
        # again when the chunk set actually changed since the last sync.
        digest = _chunks_source_digest(state)
        status = self._vector._vector_index_status(state.dataset_id)
        expected_chunks = self._vector._expected_projection_chunks(state)
        need_sync = self._vector.backend is not None and (
            dirty
            or self._vector.loaded_projections.get(state.dataset_id)
            != (self._vector.backend, digest)
            or state.index.get("vector_backend_sync_status") != "synced"
            or not status.get("index_exists")
            or int(status.get("chunk_count") or 0) != expected_chunks
        )
        if need_sync:
            self._vector._sync_vector_index_locked(state)
        self._vector._refresh_index_metadata(state)
        if need_sync or dirty or recovered_jobs:
            state.index["_persist_after_load"] = True

    def _schedule_rebuild_jobs(self) -> None:
        self._rebuild._schedule_rebuild_jobs()

    def _claim_next_rebuild_jobs_locked(self, *, limit: int | None = None) -> list[tuple[str, str]]:
        return self._rebuild._claim_next_rebuild_jobs_locked(limit=limit)

    def _start_rebuild_threads(self, starts: list[tuple[str, str]]) -> None:
        self._rebuild._start_rebuild_threads(starts)

    def _run_rebuild_job(
        self, dataset_id: str, job_id: str, *, claimed: bool = False, schedule_next: bool = True
    ) -> None:
        self._rebuild._run_rebuild_job(
            dataset_id, job_id, claimed=claimed, schedule_next=schedule_next
        )

    def _rebuild_job_to_dict_locked(
        self, state: _DatasetState, job: DatasetRebuildJob
    ) -> dict[str, Any]:
        return self._rebuild._rebuild_job_to_dict_locked(state, job)

    def _rebuild_queue_summary_locked(
        self, state: _DatasetState, *, tenant_id_filter: str = ""
    ) -> dict[str, Any]:
        return self._rebuild._rebuild_queue_summary_locked(state, tenant_id_filter=tenant_id_filter)

    def _resolve_file_path(self, file_path: str) -> Path:
        return self._parser._resolve_file_path(file_path)

    def _allowed_file_roots(self) -> list[Path]:
        return self._parser._allowed_file_roots()

    def _extract_file_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_file_text(path)

    def _extract_pdf_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_pdf_text(path)

    def _extract_docx_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_docx_text(path)

    def _extract_pptx_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_pptx_text(path)

    def _extract_excel_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_excel_text(path)

    def _extract_xlsx_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_xlsx_text(path)

    def _extract_xls_text(self, path: Path) -> tuple[str, str, dict[str, Any]]:
        return self._parser._extract_xls_text(path)

    def _split_text(self, text: str, *, strategy: str, chunk_size: int, chunk_overlap: int):
        return self._parser._split_text(
            text, strategy=strategy, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )

    def _query_vector_index_candidates(
        self,
        *,
        dataset_id: str,
        query: str,
        top_k: int,
        tenant_id: str,
        version: str | int,
        metadata_filter: dict[str, Any],
    ) -> list[RetrievedChunk] | None:
        return self._vector._query_vector_index_candidates(
            dataset_id=dataset_id,
            query=query,
            top_k=top_k,
            tenant_id=tenant_id,
            version=version,
            metadata_filter=metadata_filter,
        )

    def _sync_vector_index_locked(self, state: _DatasetState) -> None:
        self._vector._sync_vector_index_locked(state)

    def _vector_index_backend_name(self) -> str:
        return self._vector._vector_index_backend_name()

    def _vector_index_status(self, dataset_id: str) -> dict[str, Any]:
        return self._vector._vector_index_status(dataset_id)

    def _refresh_index_metadata(self, state: _DatasetState) -> None:
        self._vector._refresh_index_metadata(state)

    def _load_persisted_state(self) -> None:
        self._repository._load_persisted_state()

    def _persist_locked(self) -> None:
        self._repository._persist_locked()

    _renumber_chunks = staticmethod(_renumber_chunks)

    _resolve_document_version = staticmethod(_resolve_document_version)

    _resolve_document_for_version = staticmethod(_resolve_document_for_version)

    _document_text_locked = staticmethod(_document_text_locked)

    _rebuild_job_queue_position_locked = staticmethod(_rebuild_job_queue_position_locked)

    _recover_rebuild_jobs_locked = staticmethod(_recover_rebuild_jobs_locked)

    @property
    def _datasets(self) -> dict[str, _DatasetState]:
        return self._repository.datasets

    @_datasets.setter
    def _datasets(self, value: dict[str, _DatasetState]) -> None:
        self._repository.datasets = value

    @property
    def _lock(self) -> DatasetStateLock:
        return self._repository.lock

    @property
    def _storage_path(self) -> Path:
        return self._repository.storage_path

    @property
    def _allowed_roots(self) -> list[Path] | None:
        return self._parser._allowed_roots

    @_allowed_roots.setter
    def _allowed_roots(self, value: list[Path] | None) -> None:
        self._parser._allowed_roots = value

    @property
    def _chunker(self) -> SemanticChunker:
        return self._parser._chunker

    @_chunker.setter
    def _chunker(self, value: SemanticChunker) -> None:
        self._parser._chunker = value

    @property
    def _embedder(self) -> Callable[[str], list[float]] | None:
        return self._vector.embedder

    @_embedder.setter
    def _embedder(self, value: Callable[[str], list[float]] | None) -> None:
        self._vector.embedder = value

    @property
    def _vector_index_backend(self) -> DatasetVectorIndexBackend | None:
        return self._vector.backend

    @_vector_index_backend.setter
    def _vector_index_backend(self, value: DatasetVectorIndexBackend | None) -> None:
        self._vector.backend = value

    @property
    def _rebuild_owner(self) -> str:
        return self._rebuild.owner

    @_rebuild_owner.setter
    def _rebuild_owner(self, value: str) -> None:
        self._rebuild.owner = value

    @property
    def _rebuild_shutdown(self) -> bool:
        return self._rebuild.shutdown

    @_rebuild_shutdown.setter
    def _rebuild_shutdown(self, value: bool) -> None:
        self._rebuild.shutdown = value

    @property
    def _rebuild_threads(self) -> set[Thread]:
        return self._rebuild.threads

    @_rebuild_threads.setter
    def _rebuild_threads(self, value: set[Thread]) -> None:
        self._rebuild.threads = value

    @property
    def _max_concurrent_rebuild_jobs(self) -> int:
        return self._rebuild.max_concurrent_jobs

    @_max_concurrent_rebuild_jobs.setter
    def _max_concurrent_rebuild_jobs(self, value: int) -> None:
        self._rebuild.max_concurrent_jobs = value

    @property
    def _rebuild_workers_enabled(self) -> bool:
        return self._rebuild.workers_enabled

    @_rebuild_workers_enabled.setter
    def _rebuild_workers_enabled(self, value: bool) -> None:
        self._rebuild.workers_enabled = value
