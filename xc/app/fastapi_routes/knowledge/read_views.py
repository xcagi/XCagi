"""Dataset status, graphs and retrieval views with explicit access providers."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

from fastapi import HTTPException, Request

from app.application.dataset_rag.models import _clean_key
from app.application.dataset_rag_app_service import (
    DatasetRagApplicationService,
    read_dataset_rebuild_job,
)
from app.application.knowledge.protocols import AccessResolver
from app.application.knowledge.serialization import _public_dataset_payload
from app.application.persy_memory_app_service import PersyMemoryApplicationService
from app.domain.dataset_rag.metadata_condition import with_query_tags
from app.fastapi_routes.knowledge.schemas import QueryRequest
from app.utils.operational_errors import RECOVERABLE_ERRORS


class DatasetViews:
    def __init__(
        self,
        *,
        service: Callable[[], DatasetRagApplicationService],
        access: AccessResolver,
        tenant_scope: Callable[[Any], str],
        memories: Callable[[], PersyMemoryApplicationService],
        dataset_id: str,
        logger: logging.Logger,
    ) -> None:
        self._service = service
        self._access = access
        self._tenant_scope = tenant_scope
        self._memories = memories
        self._dataset_id = dataset_id
        self._logger = logger

    def status_all(self, request: Request, include_documents: bool = True) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                self._service().status(
                    access_context=self._access(request), include_documents=include_documents
                )
            ),
        )

    def status(
        self, dataset_id: str, request: Request, include_documents: bool = True
    ) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                self._service().status(
                    dataset_id,
                    tenant_id=self._tenant_scope(access),
                    access_context=access,
                    include_documents=bool(include_documents),
                )
            ),
        )

    def document_directory(
        self,
        dataset_id: str,
        request: Request,
        *,
        offset: int = 0,
        limit: int = 50,
        query: str = "",
        tag: str = "",
    ) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                self._service().document_directory(
                    dataset_id,
                    tenant_id=self._tenant_scope(access),
                    access_context=access,
                    offset=offset,
                    limit=limit,
                    query=query,
                    tag=tag,
                )
            ),
        )

    def document_chunks(
        self,
        dataset_id: str,
        document_id: str,
        request: Request,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                self._service().document_chunks(
                    dataset_id,
                    document_id,
                    tenant_id=self._tenant_scope(access),
                    offset=offset,
                    limit=limit,
                    access_context=access,
                )
            ),
        )

    def set_chunk_enabled(
        self,
        dataset_id: str,
        document_id: str,
        key: str,
        request: Request,
        *,
        version: int,
        enabled: bool,
    ) -> dict[str, Any]:
        return self._service().set_chunk_enabled(
            dataset_id,
            document_id,
            key,
            version=version,
            enabled=enabled,
            access_context=self._access(request),
        )

    def record_feedback(self, dataset_id: str, request: Request, payload: Any) -> dict[str, Any]:
        """Record one thumb up/down on the answer the user just saw."""
        access = self._access(request)
        citations = [
            dict(row) for row in (getattr(payload, "citations", []) or []) if isinstance(row, dict)
        ]
        return cast(
            "dict[str, Any]",
            self._service().record_feedback(
                dataset_id=dataset_id,
                rating=str(payload.rating),
                query=str(getattr(payload, "query", "") or ""),
                answer=str(getattr(payload, "answer", "") or ""),
                comment=str(getattr(payload, "comment", "") or ""),
                citations=citations,
                tenant_id=str(getattr(payload, "tenant_id", "") or ""),
                access_context=access,
            ),
        )

    def feedback_summary(
        self, dataset_id: str, request: Request, *, limit: int = 20
    ) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().feedback_summary(
                dataset_id,
                tenant_id=self._tenant_scope(access),
                limit=limit,
                access_context=access,
            ),
        )

    def export_dataset(
        self, dataset_id: str, request: Request, *, tenant_id: str = ""
    ) -> dict[str, Any]:
        access = self._access(request)
        if tenant_id and not _clean_key(tenant_id, default=""):
            raise HTTPException(422, "请选择有效的导出租户")
        return cast(
            "dict[str, Any]",
            self._service().export_dataset(
                dataset_id,
                tenant_id=tenant_id or self._tenant_scope(access),
                access_context=access,
            ),
        )

    def import_dataset(self, dataset_id: str, request: Request, payload: Any) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().import_dataset(
                dataset_id,
                dict(getattr(payload, "payload", {}) or {}),
                overwrite=bool(getattr(payload, "overwrite", False)),
                access_context=self._access(request),
            ),
        )

    def create_api_key(self, dataset_id: str, request: Request, payload: Any) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().create_api_key(
                dataset_id,
                label=str(getattr(payload, "label", "") or ""),
                access_context=self._access(request),
            ),
        )

    def list_api_keys(self, dataset_id: str, request: Request) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().list_api_keys(dataset_id, access_context=self._access(request)),
        )

    def revoke_api_key(self, dataset_id: str, token_id: str, request: Request) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().revoke_api_key(
                dataset_id, token_id, access_context=self._access(request)
            ),
        )

    def query_gaps(self, dataset_id: str, request: Request, *, limit: int = 20) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().query_gaps(
                dataset_id,
                tenant_id=self._tenant_scope(access),
                limit=limit,
                access_context=access,
            ),
        )

    def clear_query_gaps(self, dataset_id: str, request: Request) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().clear_query_gaps(
                dataset_id,
                tenant_id=self._tenant_scope(access),
                access_context=access,
            ),
        )

    def synonyms(self, dataset_id: str, request: Request) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().synonyms(dataset_id, access_context=self._access(request)),
        )

    def update_synonyms(self, dataset_id: str, request: Request, payload: Any) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            self._service().set_synonyms(
                dataset_id,
                dict(getattr(payload, "synonyms", {}) or {}),
                access_context=self._access(request),
            ),
        )

    def qa_pairs(self, dataset_id: str, request: Request) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().qa_pairs(
                dataset_id,
                tenant_id=self._tenant_scope(access),
                access_context=access,
            ),
        )

    def update_qa_pairs(self, dataset_id: str, request: Request, payload: Any) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().set_qa_pairs(
                dataset_id,
                getattr(payload, "pairs", []),
                tenant_id=self._tenant_scope(access),
                replace=bool(getattr(payload, "replace", True)),
                access_context=access,
            ),
        )

    def delete_qa_pairs(self, dataset_id: str, request: Request) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            self._service().delete_qa_pairs(
                dataset_id,
                tenant_id=self._tenant_scope(access),
                access_context=access,
            ),
        )

    def graph(self, dataset_id: str, request: Request, limit: int = 80) -> dict[str, Any]:
        from app.application.persy_memory_app_service import merge_memory_graph

        access = self._access(request)
        tenant_id = self._tenant_scope(access)
        memory_graph: dict[str, Any] = {"success": True, "nodes": [], "edges": [], "stats": {}}
        graph_limit = limit
        if dataset_id == self._dataset_id:
            memory_graph = self._memories().graph(
                access_context=access, limit=max(8, min(40, int(limit * 0.28)))
            )
            if memory_graph.get("nodes"):
                graph_limit = max(20, int(limit * 0.62))
        base_graph = self._service().knowledge_graph(
            dataset_id, tenant_id=tenant_id, limit=graph_limit, access_context=access
        )
        if not base_graph.get("success") or not memory_graph.get("success"):
            return cast("dict[str, Any]", _public_dataset_payload(base_graph))
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(merge_memory_graph(base_graph, memory_graph, limit=limit)),
        )

    def job(self, dataset_id: str, job_id: str, request: Request) -> dict[str, Any]:
        access = self._access(request)
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                read_dataset_rebuild_job(dataset_id, job_id, access_context=access)
            ),
        )

    def overview(
        self,
        request: Request,
        *,
        snapshot: Callable[[Request | None], dict[str, Any]],
        include_documents: bool = True,
    ) -> dict[str, Any]:
        """Admin/full-knowledge overview across all governed datasets."""
        access = self._access(request)
        overview = self._service().status(
            access_context=access, include_documents=include_documents
        )
        snap = snapshot(request)
        datasets = overview.get("datasets") if isinstance(overview, dict) else {}
        return cast(
            "dict[str, Any]",
            _public_dataset_payload(
                {
                    "success": True,
                    "omniscient": True,
                    "rag_enabled": snap["rag_enabled"],
                    "embedder_available": snap["embedder_available"],
                    "semantic_embedding_available": snap["semantic_embedding_available"],
                    "recommended_dataset_id": snap["recommended_dataset_id"],
                    "dataset_count": snap["dataset_count"],
                    "document_count": snap["dataset_document_count"],
                    "chunk_count": snap["dataset_chunk_count"],
                    "datasets": datasets if isinstance(datasets, dict) else {},
                    "is_admin": bool(getattr(access, "is_admin", False)) if access else False,
                }
            ),
        )

    async def stream_answer(
        self, dataset_id: str, request: Request, payload: Any
    ) -> AsyncIterator[dict[str, Any]]:
        """逐事件转发知识库流式答案（meta / delta / done）。"""
        access = self._access(request)
        async for event in self._service().stream_answer(
            dataset_id=dataset_id,
            query=str(payload.query),
            top_k=int(payload.top_k),
            tenant_id=str(getattr(payload, "tenant_id", "") or ""),
            version=getattr(payload, "version", "") or "",
            metadata_filter=with_query_tags(
                getattr(payload, "metadata_filter", {}) or {}, getattr(payload, "tags", None)
            ),
            rerank=bool(getattr(payload, "rerank", False)),
            rerank_score_threshold=getattr(payload, "rerank_score_threshold", None),
            history=list(getattr(payload, "history", []) or []),
            min_relevance=getattr(payload, "min_relevance", 0.0),
            max_context_chars=getattr(payload, "max_context_chars", 0),
            mmr_lambda=getattr(payload, "mmr_lambda", 0.0),
            retrieval_mode=str(getattr(payload, "retrieval_mode", "hybrid") or "hybrid"),
            vector_weight=float(getattr(payload, "vector_weight", 1.0)),
            keyword_weight=float(getattr(payload, "keyword_weight", 1.0)),
            expand_section=bool(getattr(payload, "expand_section", False)),
            access_context=access,
        ):
            yield event

    def query_all(
        self, req: QueryRequest, request: Request, *, rag_enabled: Callable[[], bool]
    ) -> dict[str, Any]:
        """Query across all datasets visible to the caller (admin = full platform)."""
        access = self._access(request)
        receipt: dict[str, Any] = {
            "success": False,
            "query": req.query,
            "chunks": [],
            "citations": [],
            "rag_enabled": rag_enabled(),
            "omniscient": True,
            "dataset_hits": 0,
            "complete": False,
            "partial": False,
            "failed_dataset_count": 0,
        }
        if not req.query.strip():
            return {**receipt, "error_code": "empty_query", "message": "query is required"}
        service = self._service()
        overview = service.status(access_context=access)
        if not isinstance(overview, dict) or overview.get("success") is not True:
            denied = (
                isinstance(overview, dict)
                and overview.get("error_code") == "dataset_permission_denied"
            )
            return {
                **receipt,
                "error_code": (
                    "dataset_permission_denied" if denied else "dataset_overview_unavailable"
                ),
            }
        datasets = overview.get("datasets")
        if not isinstance(datasets, dict):
            return {**receipt, "error_code": "dataset_overview_unavailable"}
        merged: list[dict[str, Any]] = []
        failed = 0
        per_ds = max(1, min(int(req.top_k), 20))
        for dataset_id in datasets:
            result = service.query(
                dataset_id=str(dataset_id),
                query=req.query,
                top_k=per_ds,
                access_context=access,
                rerank=True,
            )
            if not isinstance(result, dict) or result.get("success") is not True:
                failed += 1
                continue
            for chunk in result.get("chunks") or []:
                if not isinstance(chunk, dict):
                    continue
                item = dict(chunk)
                item["dataset_id"] = str(dataset_id)
                merged.append(item)
        merged.sort(key=lambda item: float(item.get("score") or 0.0), reverse=True)
        top = merged[: max(1, min(int(req.top_k), 50))]
        receipt.update(
            success=failed == 0 or failed < len(datasets),
            complete=failed == 0,
            partial=0 < failed < len(datasets),
            failed_dataset_count=failed,
            chunks=top,
            dataset_hits=len({str(c.get("dataset_id") or "") for c in top if c.get("dataset_id")}),
        )
        if failed:
            receipt["error_code"] = (
                "dataset_query_incomplete" if receipt["partial"] else "dataset_query_failed"
            )
        return receipt

    def snapshot(
        self,
        request: Request | None = None,
        *,
        embedder_available: Callable[[], bool],
        rag_enabled: Callable[[], bool],
    ) -> dict[str, Any]:
        dataset_count = 0
        dataset_docs = 0
        dataset_chunks = 0
        recommended = self._dataset_id
        try:
            access = self._access(request) if request is not None else None
            overview = self._service().status(access_context=access, include_documents=False)
            # Public health remains available without dataset permission and exposes zero counts.
            if overview.get("error_code") != "dataset_permission_denied":
                datasets = overview.get("datasets")
                if overview.get("success") is not True or not isinstance(datasets, dict):
                    raise ValueError("dataset overview unavailable")
                dataset_count = len(datasets)
                dataset_docs = int(overview["document_count"])
                dataset_chunks = int(overview["chunk_count"])
                nonempty = [
                    (key, int((val or {}).get("document_count") or 0))
                    for key, val in datasets.items()
                    if isinstance(val, dict)
                ]
                nonempty.sort(key=lambda item: item[1], reverse=True)
                persy_docs = next((n for key, n in nonempty if key == self._dataset_id), 0)
                if persy_docs <= 0 and nonempty and (nonempty[0][1] > 0):
                    recommended = nonempty[0][0]
        except RECOVERABLE_ERRORS as exc:
            if request is None:
                raise
            self._logger.warning("dataset overview for health failed: %s", exc)
            raise HTTPException(503, "无法读取知识库状态") from exc
        embedder_ok = embedder_available()
        return {
            "rag_enabled": rag_enabled(),
            "embedder_available": embedder_ok,
            "semantic_embedding_available": embedder_ok,
            "indexed_sources": dataset_docs,
            "indexed_chunks": dataset_chunks,
            "dataset_count": dataset_count,
            "dataset_document_count": dataset_docs,
            "dataset_chunk_count": dataset_chunks,
            "recommended_dataset_id": recommended,
        }
