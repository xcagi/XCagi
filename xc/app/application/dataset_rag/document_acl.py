"""Document-level access control inside one tenant.

租户隔离仍是硬边界；ACL 只在该租户内按主体（actor）进一步收窄可见范围。
文档元数据键为 ``acl``，形如 ``{"allow_actors": [...], "deny_actors": [...]}``。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from app.application.dataset_rag.access_policy import (
    DATASET_ADMIN_PERMISSION,
    _coerce_access_context,
)
from app.application.dataset_rag.models import DatasetAccessContext, DatasetDocument

if TYPE_CHECKING:
    from app.application.dataset_rag.repository import DatasetRepository

ACL_METADATA_KEY = "acl"
ACL_ALLOW_ACTORS = "allow_actors"
ACL_DENY_ACTORS = "deny_actors"
_ACL_KEYS = frozenset({ACL_ALLOW_ACTORS, ACL_DENY_ACTORS})
_MAX_PRINCIPALS = 200
_MAX_PRINCIPAL_LENGTH = 160


def normalize_document_acl(value: Any) -> dict[str, list[str]]:
    """校验并归一化 ACL；非法输入抛 ValueError，空值返回空字典。"""
    if value is None or value == {}:
        return {}
    if not isinstance(value, dict):
        raise ValueError("acl must be an object")
    unknown = set(value) - _ACL_KEYS
    if unknown:
        raise ValueError(f"unsupported acl keys: {', '.join(sorted(map(str, unknown)))}")
    normalized: dict[str, list[str]] = {}
    for key in (ACL_ALLOW_ACTORS, ACL_DENY_ACTORS):
        raw = value.get(key)
        if raw is None:
            continue
        if not isinstance(raw, (list, tuple)):
            raise ValueError(f"acl.{key} must be a list of actor ids")
        seen: dict[str, None] = {}
        for item in raw:
            principal = str(item).strip()
            if not principal:
                continue
            if len(principal) > _MAX_PRINCIPAL_LENGTH:
                raise ValueError(f"acl.{key} entry is too long")
            seen.setdefault(principal, None)
        if len(seen) > _MAX_PRINCIPALS:
            raise ValueError(f"acl.{key} cannot exceed {_MAX_PRINCIPALS} entries")
        if seen:
            normalized[key] = list(seen)
    return normalized


def document_acl(metadata: dict[str, Any] | None) -> dict[str, list[str]]:
    return normalize_document_acl((metadata or {}).get(ACL_METADATA_KEY))


def document_visible_to(
    metadata: dict[str, Any] | None,
    access_context: DatasetAccessContext | dict[str, Any] | None,
) -> bool:
    """判断文档是否对当前主体可见；无 ACL 时保持租户级默认可见。"""
    acl = document_acl(metadata)
    if not acl:
        return True
    context = _coerce_access_context(access_context)
    # 系统内部调用（没有主体上下文）沿用既有行为；HTTP 入口始终带上下文。
    if context is None:
        return True
    if context.is_admin or DATASET_ADMIN_PERMISSION in context.permissions:
        return True
    actor = str(context.actor_id or "").strip()
    denied = acl.get(ACL_DENY_ACTORS) or []
    if actor and actor in denied:
        return False
    allowed = acl.get(ACL_ALLOW_ACTORS) or []
    if allowed:
        return bool(actor) and actor in allowed
    return True


def document_chunks_visible(
    chunks: Iterable[Any],
    document_id: str,
    access_context: DatasetAccessContext | dict[str, Any] | None,
    *,
    tenant_id: str | None = None,
) -> bool:
    """Check matching originals on the caller's locked snapshot.

    A legacy chunk may retain a document identity without its manifest. Its
    replacement requires explicit original tenant ownership as well as ACL
    visibility; an absent or conflicting owner cannot be inferred from input.
    Manifest-backed callers retain their existing ACL-only chunk check.
    """
    return all(
        (tenant_id is None or (chunk.metadata or {}).get("tenant_id") == tenant_id)
        and document_visible_to(chunk.metadata, access_context)
        for chunk in chunks
        if (chunk.metadata or {}).get("document_id") == document_id
    )


def document_object_visible(
    original: DatasetDocument,
    chunks: Iterable[Any],
    access_context: DatasetAccessContext | dict[str, Any] | None,
) -> bool:
    """Preserve the manifest and its chunks' existing ACL boundary."""
    return document_visible_to(original.metadata, access_context) and document_chunks_visible(
        chunks, original.document_id, access_context
    )


def document_read_filter(
    dataset_id: str,
    access_context: DatasetAccessContext | dict[str, Any] | None,
) -> Callable[[dict[str, Any] | None], bool]:
    """Combine the document ACL with the live local source grant for this read."""
    from app.application.local_file_access.service import DATASET_ID

    if dataset_id != DATASET_ID:
        return lambda metadata: document_visible_to(metadata, access_context)

    @lru_cache(maxsize=64)
    def source_grants(tenant: int) -> tuple[set[int], set[str]] | None:
        from sqlalchemy import and_
        from sqlalchemy.exc import SQLAlchemyError

        from app.db.models.local_file import LocalFileDocument, LocalFileGrant
        from app.db.session import get_db
        from app.infrastructure.tenant_scope import tenant_scope

        try:
            with tenant_scope(tenant), get_db() as db:
                rows = (
                    db.query(
                        LocalFileGrant.id,
                        LocalFileGrant.is_active,
                        LocalFileDocument.document_id,
                    )
                    .outerjoin(
                        LocalFileDocument,
                        and_(
                            LocalFileGrant.is_active.is_(False),
                            LocalFileDocument.grant_id == LocalFileGrant.id,
                            LocalFileDocument.tenant_id == tenant,
                            LocalFileDocument.owner_user_id == LocalFileGrant.owner_user_id,
                        ),
                    )
                    .filter(LocalFileGrant.tenant_id == tenant)
                )
                active: set[int] = set()
                withdrawn: set[str] = set()
                for grant_id, is_active, doc_id in rows:
                    if is_active:
                        active.add(grant_id)
                    elif doc_id:
                        withdrawn.add(doc_id)
                return active, withdrawn
        except (SQLAlchemyError, OSError):
            return None

    def visible(metadata: dict[str, Any] | None) -> bool:
        if not document_visible_to(metadata, access_context):
            return False
        metadata = metadata or {}
        marked = metadata.get("local_file") is True
        doc_key = metadata.get("document_id")
        if not marked and not doc_key:
            return True
        tenant = str(metadata.get("tenant_id", ""))
        if not (tenant.isascii() and tenant.isdecimal() and 0 < len(tenant) <= 19):
            return not marked
        tenant_id = int(tenant)
        if not 0 < tenant_id < 2**63:
            return not marked
        scope = source_grants(tenant_id)
        if scope is None:
            return False
        active, withdrawn = scope
        # Legacy orphan chunks can lack source markers. Check their same-tenant
        # index identity before deciding whether they are independent records.
        if doc_key and (not isinstance(doc_key, str) or doc_key in withdrawn):
            return False
        return not marked or (
            type(metadata.get("grant_id")) is int and metadata["grant_id"] in active
        )

    return visible


def filter_chunks_by_acl(
    chunks: list[Any],
    access_context: DatasetAccessContext | dict[str, Any] | None,
    *,
    dataset_id: str = "",
) -> list[Any]:
    visible = document_read_filter(dataset_id, access_context)
    return [chunk for chunk in chunks if visible(getattr(chunk, "metadata", None))]


def document_replacement_denial(
    previous: DatasetDocument | None,
    chunks: Iterable[Any],
    document_id: str,
    tenant_id: str,
    access_context: DatasetAccessContext | dict[str, Any] | None,
) -> str | None:
    """The same original-object rule applies before and inside the write lock."""
    if previous is not None:
        if previous.tenant_id != tenant_id:
            return "dataset_document_conflict"
        if not document_object_visible(previous, chunks, access_context):
            return "dataset_document_not_found"
    elif not document_chunks_visible(chunks, document_id, access_context, tenant_id=tenant_id):
        return "dataset_document_conflict"
    return None


def read_document_replacement_denial(
    repository: DatasetRepository,
    dataset_id: str,
    document_id: str,
    tenant_id: str,
    access_context: DatasetAccessContext | dict[str, Any] | None,
) -> str | None:
    """Reject known inaccessible originals without initializing vector projections.

    This atomic committed snapshot can only reject. It never authorizes a write;
    the caller must repeat the original-object check under its current write lock.
    """
    from app.application.dataset_rag.models import _dict_to_retrieved_chunk, _document_from_dict

    if not document_id:
        return None
    from app.application.dataset_rag.repository import _load_snapshot

    snapshot = _load_snapshot(repository.storage_path).get(dataset_id)
    if snapshot is None:
        return None
    if not isinstance(snapshot, dict) or snapshot.get("dataset_id", dataset_id) != dataset_id:
        raise ValueError("invalid original dataset identity")
    documents, rows = snapshot.get("documents"), snapshot.get("chunks")
    if (
        not isinstance(documents, dict)
        or not isinstance(rows, list)
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ValueError("invalid original dataset objects")
    raw = documents.get(document_id)
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("invalid original dataset document")
    return document_replacement_denial(
        _document_from_dict(raw) if raw is not None else None,
        (
            _dict_to_retrieved_chunk(row)
            for row in rows
            if not isinstance(row.get("metadata"), dict)
            or row["metadata"].get("document_id") == document_id
        ),
        document_id,
        tenant_id,
        access_context,
    )
