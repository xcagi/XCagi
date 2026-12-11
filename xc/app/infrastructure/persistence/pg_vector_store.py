from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.domain.excel.ports import VectorStorePort
from app.domain.excel.vector_scope import ExcelVectorOwner, require_excel_owner

logger = logging.getLogger(__name__)


class PgVectorStore(VectorStorePort):
    """基于 PostgreSQL + pgvector 的向量存储实现。"""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        from app.db.bootstrap.guarded import enabled

        if enabled():
            with self._engine.connect() as conn:
                columns = {
                    row[0]
                    for row in conn.execute(
                        text(
                            "SELECT attname FROM pg_attribute WHERE attrelid=to_regclass('excel_vector_indexes') "
                            "AND attnum>0 AND NOT attisdropped"
                        )
                    )
                }
                if not {"owner_tenant", "owner_actor", "owner_mod"}.issubset(columns):
                    raise PermissionError("Excel index ownership migration is required")
        else:
            self._ensure_tables()

    @property
    def _engine(self) -> Engine:
        # Resolve on use so an authoritative pool refresh cannot leave a stale borrower.
        from app.db import _get_engine_for_url

        return _get_engine_for_url(self._database_url)

    def _ensure_tables(self) -> None:
        with self._engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS excel_vector_indexes (
                        index_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        source_file TEXT NOT NULL,
                        created_at DOUBLE PRECISION NOT NULL,
                        updated_at DOUBLE PRECISION NOT NULL,
                        chunk_count INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS excel_vector_chunks (
                        chunk_id TEXT PRIMARY KEY,
                        index_id TEXT NOT NULL REFERENCES excel_vector_indexes(index_id) ON DELETE CASCADE,
                        content TEXT NOT NULL,
                        embedding vector(256) NOT NULL,
                        metadata JSONB NOT NULL,
                        created_at DOUBLE PRECISION NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_excel_vector_chunks_index_id ON excel_vector_chunks(index_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_excel_vector_chunks_embedding ON excel_vector_chunks USING ivfflat (embedding vector_cosine_ops)"
                )
            )
            for column in ("owner_tenant", "owner_actor", "owner_mod"):
                conn.execute(
                    text(f"ALTER TABLE excel_vector_indexes ADD COLUMN IF NOT EXISTS {column} TEXT")
                )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_excel_vector_owner "
                    "ON excel_vector_indexes(owner_tenant,owner_actor,owner_mod)"
                )
            )

    @staticmethod
    def _owner_params(owner: ExcelVectorOwner) -> dict[str, str]:
        return dict(zip(("owner_tenant", "owner_actor", "owner_mod"), owner.values, strict=True))

    def create_or_update_index(
        self, index_id: str, name: str, source_file: str, *, owner: ExcelVectorOwner | None = None
    ) -> None:
        owner = require_excel_owner(owner)
        with self._engine.begin() as conn:
            self._write_index(conn, index_id, name, source_file, time.time(), owner)

    @staticmethod
    def _write_index(
        conn, index_id: str, name: str, source_file: str, now: float, owner: ExcelVectorOwner
    ) -> None:
        result = conn.execute(
            text(
                """
                INSERT INTO excel_vector_indexes(index_id, name, source_file, created_at, updated_at,
                    chunk_count, owner_tenant, owner_actor, owner_mod)
                VALUES(:index_id, :name, :source_file, :created_at, :updated_at, 0,
                    :owner_tenant, :owner_actor, :owner_mod)
                ON CONFLICT(index_id) DO UPDATE
                SET name = EXCLUDED.name,
                    source_file = EXCLUDED.source_file,
                    updated_at = EXCLUDED.updated_at
                WHERE excel_vector_indexes.owner_tenant=EXCLUDED.owner_tenant
                    AND excel_vector_indexes.owner_actor=EXCLUDED.owner_actor
                    AND excel_vector_indexes.owner_mod=EXCLUDED.owner_mod
                """
            ),
            {
                "index_id": index_id,
                "name": name,
                "source_file": source_file,
                "created_at": now,
                "updated_at": now,
                **PgVectorStore._owner_params(owner),
            },
        )
        if result.rowcount != 1:
            raise PermissionError("Excel index ownership did not match")

    @staticmethod
    def _owned(conn, index_id: str, owner: ExcelVectorOwner, *, lock: bool = False) -> bool:
        return (
            conn.execute(
                text(
                    "SELECT 1 FROM excel_vector_indexes WHERE index_id=:index_id "
                    "AND owner_tenant=:owner_tenant AND owner_actor=:owner_actor AND owner_mod=:owner_mod"
                    + (" FOR UPDATE" if lock else "")
                ),
                {"index_id": index_id, **PgVectorStore._owner_params(owner)},
            ).first()
            is not None
        )

    def upsert_chunks(
        self, index_id: str, chunks: list[dict[str, Any]], *, owner: ExcelVectorOwner | None = None
    ) -> int:
        owner = require_excel_owner(owner)
        if not chunks:
            return 0
        with self._engine.begin() as conn:
            if not self._owned(conn, index_id, owner, lock=True):
                raise PermissionError("Excel index ownership did not match")
            self._replace_chunks(conn, index_id, chunks, time.time())
        return len(chunks)

    @staticmethod
    def _replace_chunks(conn, index_id: str, chunks: list[dict[str, Any]], now: float) -> None:
        conn.execute(
            text("DELETE FROM excel_vector_chunks WHERE index_id = :index_id"),
            {"index_id": index_id},
        )
        for chunk in chunks:
            conn.execute(
                text(
                    """
                    INSERT INTO excel_vector_chunks(chunk_id, index_id, content, embedding, metadata, created_at)
                    VALUES(
                        :chunk_id,
                        :index_id,
                        :content,
                        CAST(:embedding AS vector),
                        CAST(:metadata AS jsonb),
                        :created_at
                    )
                    """
                ),
                {
                    "chunk_id": chunk["chunk_id"],
                    "index_id": index_id,
                    "content": chunk["content"],
                    "embedding": json.dumps(chunk["embedding"], ensure_ascii=False),
                    "metadata": json.dumps(chunk.get("metadata", {}), ensure_ascii=False),
                    "created_at": now,
                },
            )
        conn.execute(
            text(
                """
                UPDATE excel_vector_indexes
                SET chunk_count = :chunk_count, updated_at = :updated_at
                WHERE index_id = :index_id
                """
            ),
            {"chunk_count": len(chunks), "updated_at": now, "index_id": index_id},
        )

    def replace_index(
        self,
        index_id: str,
        name: str,
        source_file: str,
        chunks: list[dict[str, Any]],
        *,
        owner: ExcelVectorOwner | None = None,
    ) -> int:
        owner = require_excel_owner(owner)
        if not chunks:
            raise ValueError("Cannot publish an empty Excel index")
        now = time.time()
        with self._engine.begin() as conn:
            self._write_index(conn, index_id, name, source_file, now, owner)
            self._replace_chunks(conn, index_id, chunks, now)
        return len(chunks)

    def query(
        self,
        index_id: str,
        query_vector: list[float],
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
        *,
        owner: ExcelVectorOwner | None = None,
    ) -> list[dict[str, Any]]:
        owner = require_excel_owner(owner)
        with self._engine.begin() as conn:
            if not self._owned(conn, index_id, owner):
                raise PermissionError("Excel index ownership did not match")
            rows = (
                conn.execute(
                    text(
                        """
                    SELECT
                        c.chunk_id,
                        c.content,
                        c.metadata,
                        1 - (c.embedding <=> CAST(:query_vector AS vector)) AS score
                    FROM excel_vector_chunks c JOIN excel_vector_indexes i ON i.index_id=c.index_id
                    WHERE c.index_id = :index_id
                      AND i.owner_tenant=:owner_tenant AND i.owner_actor=:owner_actor AND i.owner_mod=:owner_mod
                      AND NOT EXISTS (
                          SELECT 1 FROM jsonb_each(CAST(:filters AS jsonb)) AS f(key, value)
                          WHERE c.metadata -> f.key IS DISTINCT FROM f.value
                      )
                    ORDER BY c.embedding <=> CAST(:query_vector AS vector)
                    LIMIT :top_k
                    """
                    ),
                    {
                        "index_id": index_id,
                        "query_vector": json.dumps(query_vector, ensure_ascii=False),
                        "top_k": max(int(top_k), 1),
                        "filters": json.dumps(filters or {}, ensure_ascii=False),
                        **self._owner_params(owner),
                    },
                )
                .mappings()
                .all()
            )
        return [
            {
                "chunk_id": row["chunk_id"],
                "content": row["content"],
                "metadata": row["metadata"] or {},
                "score": float(row["score"] or 0.0),
            }
            for row in rows
        ]

    def list_indexes(self, *, owner: ExcelVectorOwner | None = None) -> list[dict[str, Any]]:
        owner = require_excel_owner(owner)
        with self._engine.begin() as conn:
            rows = (
                conn.execute(
                    text(
                        """
                    SELECT index_id, name, source_file, created_at, updated_at, chunk_count
                    FROM excel_vector_indexes
                    WHERE owner_tenant=:owner_tenant AND owner_actor=:owner_actor AND owner_mod=:owner_mod
                    ORDER BY updated_at DESC
                    """
                    ),
                    self._owner_params(owner),
                )
                .mappings()
                .all()
            )
        return [dict(row) for row in rows]

    def delete_index(self, index_id: str, *, owner: ExcelVectorOwner | None = None) -> bool:
        owner = require_excel_owner(owner)
        with self._engine.begin() as conn:
            if not self._owned(conn, index_id, owner, lock=True):
                return False
            conn.execute(
                text("DELETE FROM excel_vector_chunks WHERE index_id = :index_id"),
                {"index_id": index_id},
            )
            result = conn.execute(
                text("DELETE FROM excel_vector_indexes WHERE index_id = :index_id"),
                {"index_id": index_id},
            )
        return result.rowcount > 0

    def read_index_receipt(
        self, index_id: str, *, owner: ExcelVectorOwner | None = None
    ) -> dict[str, Any] | None:
        owner = require_excel_owner(owner)
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT i.index_id,i.name,i.source_file,i.created_at,i.updated_at,i.chunk_count,"
                        "c.chunk_id,c.content,c.metadata FROM excel_vector_indexes i "
                        "LEFT JOIN excel_vector_chunks c ON c.index_id=i.index_id "
                        "WHERE i.index_id=:index_id AND i.owner_tenant=:owner_tenant "
                        "AND i.owner_actor=:owner_actor AND i.owner_mod=:owner_mod ORDER BY c.chunk_id"
                    ),
                    {"index_id": index_id, **self._owner_params(owner)},
                )
                .mappings()
                .all()
            )
        if not rows:
            return None
        receipt = {
            key: rows[0][key]
            for key in (
                "index_id",
                "name",
                "source_file",
                "created_at",
                "updated_at",
                "chunk_count",
            )
        }
        receipt["chunks"] = [
            {"content": row["content"], "metadata": row["metadata"]}
            for row in rows
            if row["chunk_id"] is not None
        ]
        return receipt
