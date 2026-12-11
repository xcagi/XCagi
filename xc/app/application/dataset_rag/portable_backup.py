"""Decode portable v1 dataset backups without mutating a live repository."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.application.dataset_rag.document_acl import document_acl
from app.application.dataset_rag.models import (
    DatasetDocument,
    _dict_to_retrieved_chunk,
    _document_from_dict,
    verify_disabled_chunks,
)
from app.application.dataset_rag.qa_pairs import normalize_qa_pairs
from app.domain.app_pure.dataset_synonyms import normalize_synonyms
from app.infrastructure.rag import RetrievedChunk


@dataclass
class PortableBackup:
    actor_tenant: str
    documents: dict[str, DatasetDocument]
    chunks: list[RetrievedChunk]
    standalone_ids: set[str]
    synonyms: dict[str, list[str]]
    qa_pairs: list[dict[str, str]]


MAX_PORTABLE_DOCUMENTS = 5000
MAX_PORTABLE_CHUNKS = 50000


def validate_portable_capacity(document_count: int, chunk_count: int) -> None:
    if document_count > MAX_PORTABLE_DOCUMENTS or chunk_count > MAX_PORTABLE_CHUNKS:
        raise ValueError("export is too large (max 5000 documents / 50000 chunks)")


def parse_portable_backup(data: Any, *, dataset_key: str, actor_tenant: str) -> PortableBackup:
    if not isinstance(data, dict):
        raise ValueError("expected backup object")
    # Early portable backups omit the version and manifest counts.
    if type(data.get("version", 1)) is not int or data.get("version", 1) != 1:
        raise ValueError("unsupported backup version")
    documents_payload = data.get("documents")
    chunks_payload = data.get("chunks")
    if not isinstance(documents_payload, list) or not isinstance(chunks_payload, list):
        raise ValueError("payload must contain documents and chunks lists")
    validate_portable_capacity(len(documents_payload), len(chunks_payload))
    synonyms = normalize_synonyms(data.get("synonyms"))
    raw_qa = data.get("qa_pairs", [])
    qa_pairs = normalize_qa_pairs(raw_qa, strict=True)
    if (
        not isinstance(raw_qa, list)
        or any(not isinstance(pair, dict) for pair in raw_qa)
        or len(raw_qa) != len(qa_pairs)
    ):
        raise ValueError("invalid or repeated QA row")
    for key, rows in (
        ("document_count", documents_payload),
        ("chunk_count", chunks_payload),
        ("qa_pair_count", qa_pairs),
    ):
        if key in data and (type(data[key]) is not int or data[key] != len(rows)):
            raise ValueError("backup counts do not match its records")
    documents: dict[str, DatasetDocument] = {}
    source_tenants: set[str] = set()
    for row in documents_payload:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("document_id"), str)
            or not row["document_id"].strip()
            or row["document_id"] in documents
            or not isinstance(row.get("metadata", {}), dict)
            or not isinstance(row.get("source"), str)
            or type(row.get("version", 1)) is not int
            or type(row.get("text_length", 0)) is not int
            or type(row.get("chunk_count")) is not int
            or row["chunk_count"] <= 0
        ):
            raise ValueError("invalid or repeated document identity or chunk count")
        document = _document_from_dict(row)
        # Explicit source identities must agree before tenant rewriting. Reject
        # values that would be silently normalized into another tenant identity.
        for fields in (row, row.get("metadata", {})):
            if "tenant_id" in fields and fields["tenant_id"] != document.tenant_id:
                raise ValueError("invalid or conflicting document tenant")
        if document.version < 1 or document.text_length < 0 or not document.source.strip():
            raise ValueError("invalid document fields")
        source_tenants.add(document.tenant_id)
        document.metadata = {k: v for k, v in document.metadata.items() if not k.startswith("_")}
        document_acl(document.metadata)
        documents[document.document_id] = document
    # A scoped backup can be copied to another tenant. Never flatten a
    # multi-tenant archive into one tenant, even for an administrator.
    source_tenants.update(pair["tenant_id"] for pair in raw_qa if pair.get("tenant_id"))
    standalone_ids: set[str] = set()
    chunks = []
    counts: Counter[str] = Counter()
    positions: set[tuple[str, int, int, str]] = set()
    for row in chunks_payload:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("metadata"), dict)
            or not isinstance(row.get("text"), str)
            or not row["text"].strip()
        ):
            raise ValueError("invalid chunk record")
        metadata = row["metadata"]
        key = metadata.get("document_id")
        owner = documents.get(key)
        if "standalone" in row and (row["standalone"] is not True or owner is not None):
            raise ValueError("invalid standalone chunk marker")
        chunk = _dict_to_retrieved_chunk(row)
        if (
            not math.isfinite(chunk.score)
            or chunk.char_start < 0
            or chunk.char_end < 0
            or (chunk.char_end and chunk.char_end < chunk.char_start)
        ):
            raise ValueError("invalid chunk offsets or score")
        chunk.metadata = {k: v for k, v in metadata.items() if not k.startswith("_")}
        chunk.metadata["dataset_id"] = dataset_key
        if owner is None:
            # V1 exports without the marker allowed unlinked rows without
            # a document ID. An unmarked dangling ID signifies a broken backup.
            source_owner = metadata.get("tenant_id")
            if (
                (key and row.get("standalone") is not True)
                or (key is not None and not isinstance(key, str))
                or not isinstance(source_owner, str)
                or not source_owner.strip()
            ):
                raise ValueError("chunk missing its document or tenant")
            document_acl(metadata)
            source_tenants.add(source_owner)
            if key:
                standalone_ids.add(key)
        else:
            if "tenant_id" in metadata and metadata["tenant_id"] != owner.tenant_id:
                raise ValueError("chunk tenant differs from its document")
            position = (owner.document_id, chunk.char_start, chunk.char_end, chunk.text)
            if position in positions:
                raise ValueError("repeated document chunk")
            positions.add(position)
            acl = document_acl(owner.metadata)
            if "acl" in metadata and document_acl(metadata) != acl:
                raise ValueError("chunk ACL differs from its document")
            chunk.source = owner.source
            chunk.metadata.update(
                document_id=owner.document_id,
                source=owner.source,
                document_version=owner.version,
                version_label=owner.version_label,
            )
            if acl:
                chunk.metadata["acl"] = acl
            counts[owner.document_id] += 1
        chunks.append(chunk)
    if len(source_tenants) > 1:
        raise ValueError("restore one tenant at a time; export with ?tenant_id=<tenant>")
    actor_tenant = actor_tenant or next(iter(source_tenants), "") or "default"
    for document in documents.values():
        document.tenant_id = actor_tenant
        document.metadata["tenant_id"] = actor_tenant
    for chunk in chunks:
        chunk.metadata["tenant_id"] = actor_tenant
    verify_disabled_chunks(documents, chunks)
    if any(counts[key] != doc.chunk_count for key, doc in documents.items()):
        raise ValueError("document chunk count does not match its records")
    return PortableBackup(actor_tenant, documents, chunks, standalone_ids, synonyms, qa_pairs)
