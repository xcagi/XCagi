"""Record and review feedback and unanswered dataset queries."""

from __future__ import annotations

from typing import Any

from app.application.dataset_rag.access_policy import (
    DATASET_READ_PERMISSION,
    DATASET_WRITE_PERMISSION,
    _coerce_access_context,
    _resolve_tenant_for_access,
)
from app.application.dataset_rag.feedback import DatasetFeedbackStore, feedback_tenant
from app.application.dataset_rag.models import DatasetAccessContext, _clean_key
from app.application.dataset_rag.query_gaps import DatasetQueryGapStore
from app.application.dataset_rag.repository import DatasetRepository
from app.utils.operational_errors import RECOVERABLE_ERRORS


class DatasetQualityReview:
    def __init__(
        self,
        repository: DatasetRepository,
        feedback: DatasetFeedbackStore,
        gaps: DatasetQueryGapStore,
    ) -> None:
        self._repository = repository
        self._feedback = feedback
        self._query_gaps = gaps

    def record_feedback(
        self,
        *,
        dataset_id: str,
        rating: str,
        query: str = "",
        answer: str = "",
        comment: str = "",
        citations: list[dict[str, Any]] | None = None,
        tenant_id: str = "",
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record whether an answer was useful (thumb up/down) for quality review."""
        dataset_key = _clean_key(dataset_id, default="default")
        context = _coerce_access_context(access_context)
        tenant_key, denied = feedback_tenant(context, tenant_id, dataset_id=dataset_key)
        if denied is not None:
            return denied
        try:
            record = self._feedback.record(
                dataset_id=dataset_key,
                tenant_id=tenant_key,
                rating=str(rating or "").strip().lower(),
                query=query,
                answer=answer,
                comment=comment,
                citations=citations,
                actor_id=str(getattr(context, "actor_id", "") or ""),
            )
        except ValueError as exc:
            return {"success": False, "dataset_id": dataset_key, "message": str(exc)}
        return {"success": True, "dataset_id": dataset_key, "feedback": record}

    def feedback_summary(
        self,
        dataset_id: str,
        *,
        tenant_id: str = "",
        limit: int = 20,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dataset_key = _clean_key(dataset_id, default="default")
        context = _coerce_access_context(access_context)
        tenant_key, denied = feedback_tenant(context, tenant_id, dataset_id=dataset_key)
        if denied is not None:
            return denied
        summary = self._feedback.summary(
            dataset_id=dataset_key,
            tenant_id=tenant_key,
            limit=limit,
            repository=self._repository,
            context=context,
        )
        return {"success": True, "dataset_id": dataset_key, **summary}

    def query_gaps(
        self,
        dataset_id: str,
        *,
        tenant_id: str = "",
        limit: int = 20,
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Questions that retrieved no usable evidence, most frequent first."""
        dataset_key = _clean_key(dataset_id, default="default")
        context = _coerce_access_context(access_context)
        tenant_key, denied = _resolve_tenant_for_access(
            context,
            tenant_id,
            required_permission=DATASET_READ_PERMISSION,
            default_without_context="",
            dataset_id=dataset_key,
        )
        if denied is not None:
            return denied
        rows = self._query_gaps.list(dataset_id=dataset_key, tenant_id=tenant_key, limit=limit)
        return {
            "success": True,
            "dataset_id": dataset_key,
            "gaps": rows,
            "total": len(rows),
        }

    def clear_query_gaps(
        self,
        dataset_id: str,
        *,
        tenant_id: str = "",
        access_context: DatasetAccessContext | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dataset_key = _clean_key(dataset_id, default="default")
        context = _coerce_access_context(access_context)
        tenant_key, denied = _resolve_tenant_for_access(
            context,
            tenant_id,
            required_permission=DATASET_WRITE_PERMISSION,
            default_without_context="",
            dataset_id=dataset_key,
        )
        if denied is not None:
            return denied
        removed = self._query_gaps.clear(dataset_id=dataset_key, tenant_id=tenant_key)
        return {"success": True, "dataset_id": dataset_key, "removed": removed}

    def _record_query_gap(self, dataset_id: str, query: str, tenant_id: str) -> None:
        try:
            self._query_gaps.record(
                dataset_id=_clean_key(dataset_id, default="default"),
                tenant_id=_clean_key(tenant_id, default="") if tenant_id else "",
                query=query,
            )
        except RECOVERABLE_ERRORS:
            pass
