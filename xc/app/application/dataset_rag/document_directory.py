"""Bounded read projection over the original authorized document snapshot."""

from __future__ import annotations

from typing import Any

from app.application.dataset_rag.access_policy import (
    DATASET_READ_PERMISSION,
    _coerce_access_context,
    _resolve_tenant_for_access,
)
from app.application.dataset_rag.document_acl import document_read_filter
from app.application.dataset_rag.models import DatasetAccessContext, _clean_key
from app.application.dataset_rag.repository import DatasetRepository


def document_tags(metadata: dict[str, Any]) -> list[str]:
    raw = metadata.get("tags")
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(value).strip() for value in raw if str(value).strip()]
    return []


def document_directory(
    repository: DatasetRepository,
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
        return {"success": False, "http_status_code": 400, "message": "资料目录分页或筛选参数无效"}
    context = _coerce_access_context(access_context)
    visible = document_read_filter(dataset_key, context)
    needle, selected_tag = query.strip().casefold(), tag.strip()
    with repository.lock:
        state = repository.datasets.get(dataset_key)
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
                and (not selected_tag or selected_tag in document_tags(doc.metadata or {}))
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
