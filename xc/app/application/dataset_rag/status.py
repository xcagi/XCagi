"""Tenant-scoped dataset and rebuild status projections."""

from __future__ import annotations

from typing import Any

from app.application.dataset_rag.access_policy import (
    DATASET_READ_PERMISSION,
    _coerce_access_context,
    _resolve_tenant_for_access,
)
from app.application.dataset_rag.document_acl import document_read_filter, document_visible_to
from app.application.dataset_rag.models import (
    DatasetAccessContext,
    _clean_key,
    _DatasetState,
    _source_synced_at,
    _utc_now_iso,
)
from app.application.dataset_rag.qa_pairs import scoped_qa_pairs
from app.application.dataset_rag.rebuild_coordinator import (
    RebuildCoordinator,
    _empty_rebuild_queue_summary,
)
from app.application.dataset_rag.repository import DatasetRepository
from app.application.dataset_rag.vector_index import _semantic_embedding_available
from app.application.document_parsing.source_refresh import source_coordinates


def _document_tags(metadata: dict[str, Any]) -> list[str]:
    raw = metadata.get("tags")
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(value).strip() for value in raw if str(value).strip()]
    return []


class DatasetStatus:
    """Project tenant-scoped document, index, and durable queue status."""

    def __init__(self, *, repository: DatasetRepository, rebuild: RebuildCoordinator) -> None:
        self._repository = repository
        self._rebuild = rebuild

    def status(
        self,
        dataset_id: str = "",
        *,
        tenant_id: str = "",
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
        include_documents: bool = True,
        for_cleanup: bool = False,
    ) -> dict[str, Any]:
        tenant_filter, denied = _resolve_tenant_for_access(
            access_context,
            tenant_id,
            required_permission=DATASET_READ_PERMISSION,
            default_without_context="",
            dataset_id=_clean_key(dataset_id, default="default") if dataset_id.strip() else "",
        )
        if denied is not None:
            return denied
        context = _coerce_access_context(access_context)
        with self._repository.lock:
            if dataset_id.strip():
                dataset_key = _clean_key(dataset_id, default="default")
                state = self._repository.datasets.get(dataset_key)
                return self._status_for_state(
                    dataset_key,
                    state,
                    tenant_id_filter=tenant_filter,
                    include_documents=include_documents,
                    for_cleanup=for_cleanup,
                    access_context=context,
                )
            datasets = {
                key: self._status_for_state(
                    key,
                    state,
                    tenant_id_filter=tenant_filter,
                    include_documents=include_documents,
                    for_cleanup=for_cleanup,
                    access_context=context,
                )
                for key, state in sorted(self._repository.datasets.items())
            }
        return {
            "success": True,
            "datasets": datasets,
            "dataset_count": len(datasets),
            "document_count": sum(item["document_count"] for item in datasets.values()),
            "chunk_count": sum(item["chunk_count"] for item in datasets.values()),
            "storage_path": str(self._repository.storage_path),
            "persistent": True,
        }

    def _status_for_state(
        self,
        dataset_id: str,
        state: _DatasetState | None,
        *,
        tenant_id_filter: str = "",
        include_documents: bool = True,
        for_cleanup: bool = False,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if state is None:
            empty_index = {
                "semantic_embedding_available": _semantic_embedding_available(0),
                "embedding_count": 0,
            }
            return {
                "success": True,
                "dataset_id": dataset_id,
                "document_count": 0,
                "chunk_count": 0,
                "qa_pair_count": 0,
                "documents": [],
                "tenant_ids": [],
                "versions": [],
                "source_sync": {
                    "refreshable_documents": 0,
                    "never_synced": 0,
                    "last_synced_at": "",
                    "checked_at": _utc_now_iso(),
                },
                "index": empty_index,
                "rebuild_jobs": [],
                "rebuild_job_count": 0,
                "rebuild_queue": _empty_rebuild_queue_summary(
                    self._rebuild.max_concurrent_jobs, worker_enabled=self._rebuild.workers_enabled
                ),
                "storage_path": str(self._repository.storage_path),
                "persistent": True,
            }
        if for_cleanup:
            # A source withdrawal hides user-facing reads immediately. Physical
            # cleanup still enumerates its original tenant- and ACL-bound rows.
            visible = lambda metadata: document_visible_to(metadata, access_context)
        else:
            visible = document_read_filter(dataset_id, access_context)
        documents = [
            doc
            for doc in state.documents.values()
            if (not tenant_id_filter or doc.tenant_id == tenant_id_filter) and visible(doc.metadata)
        ]
        chunks = [
            chunk
            for chunk in state.chunks
            if (
                not tenant_id_filter
                or str((chunk.metadata or {}).get("tenant_id") or "") == tenant_id_filter
            )
            and visible(chunk.metadata)
        ]
        rebuild_job_records = [
            job
            for job in state.rebuild_jobs.values()
            if not tenant_id_filter or job.tenant_id == tenant_id_filter
        ]
        embedding_count = sum(
            1
            for chunk in chunks
            if isinstance(chunk.metadata, dict)
            and isinstance(chunk.metadata.get("_embedding"), list)
        )
        qa_pair_count = len(scoped_qa_pairs(state.index, tenant_id_filter))
        index = dict(state.index or {})
        index.pop("qa_pairs", None)
        if tenant_id_filter:
            index.update(
                {
                    "document_count": len(documents),
                    "chunk_count": len(chunks),
                    "embedding_count": embedding_count,
                    "filtered_by_tenant": tenant_id_filter,
                }
            )
        index["embedding_count"] = int(index.get("embedding_count") or embedding_count or 0)
        index["semantic_embedding_available"] = _semantic_embedding_available(
            int(index.get("embedding_count") or 0)
        )
        refreshable = [doc for doc in documents if source_coordinates(doc.metadata)]
        synced_times = [
            synced for doc in refreshable if (synced := _source_synced_at(doc.metadata)) is not None
        ]
        source_sync = {
            "refreshable_documents": len(refreshable),
            "never_synced": len(refreshable) - len(synced_times),
            "last_synced_at": (
                max(synced_times).isoformat().replace("+00:00", "Z") if synced_times else ""
            ),
            "checked_at": _utc_now_iso(),
        }
        rebuild_jobs = self._rebuild._rebuild_jobs_to_dict_locked(
            state, sorted(rebuild_job_records, key=lambda item: item.created_at, reverse=True)[:10]
        )
        return {
            "success": True,
            "dataset_id": dataset_id,
            "document_count": len(documents),
            "chunk_count": len(chunks),
            "qa_pair_count": qa_pair_count,
            "documents": [doc.to_dict() for doc in documents] if include_documents else [],
            "tenant_ids": sorted({doc.tenant_id for doc in documents}),
            "versions": sorted({doc.version_label for doc in documents}),
            "source_sync": source_sync,
            "index": index,
            "rebuild_jobs": rebuild_jobs,
            "rebuild_job_count": len(rebuild_jobs),
            "rebuild_queue": self._rebuild._rebuild_queue_summary_locked(
                state, tenant_id_filter=tenant_id_filter
            ),
            "storage_path": str(self._repository.storage_path),
            "persistent": True,
        }

    def document_directory(
        self,
        dataset_id: str,
        *,
        tenant_id: str = "",
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
        offset: int = 0,
        limit: int = 50,
        query: str = "",
        tag: str = "",
    ) -> dict[str, Any]:
        dataset_key = _clean_key(dataset_id, default="default")
        tenant, denied = _resolve_tenant_for_access(
            access_context,
            tenant_id,
            required_permission=DATASET_READ_PERMISSION,
            default_without_context="",
            dataset_id=dataset_key,
        )
        if denied is not None:
            return denied
        if (
            type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= 100
            or not isinstance(query, str)
            or len(query) > 256
            or not isinstance(tag, str)
            or len(tag) > 32
        ):
            return {
                "success": False,
                "http_status_code": 400,
                "message": "资料目录分页或筛选参数无效",
            }
        context = _coerce_access_context(access_context)
        visible = document_read_filter(dataset_key, context)
        needle, selected_tag = query.strip().casefold(), tag.strip()
        with self._repository.lock:
            state = self._repository.datasets.get(dataset_key)
            documents = (
                []
                if state is None
                else [
                    doc
                    for doc in state.documents.values()
                    if (not tenant or doc.tenant_id == tenant)
                    and visible(doc.metadata)
                    and (
                        not needle
                        or needle in doc.source.casefold()
                        or needle in doc.document_id.casefold()
                    )
                    and (not selected_tag or selected_tag in _document_tags(doc.metadata or {}))
                ]
            )
            documents.sort(key=lambda doc: (doc.source.casefold(), doc.document_id))
            total = len(documents)
            rows = [doc.to_dict() for doc in documents[offset : offset + limit]]
        return {
            "success": True,
            "dataset_id": dataset_key,
            "documents": rows,
            "total": total,
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(rows) < total,
        }
