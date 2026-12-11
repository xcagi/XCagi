from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import numpy as np

from app.domain.excel.ports import VectorStorePort
from app.domain.excel.vector_scope import ExcelVectorOwner, require_excel_owner
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.external_sqlite import connect_sqlite


def _json_values_equal(actual: Any, expected: Any) -> bool:
    """Match JSONB equality, without conflating JSON booleans and numbers."""
    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_values_equal(value, expected[key]) for key, value in actual.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _json_values_equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def rank_sqlite_vector_rows(
    rows: Iterable[sqlite3.Row | tuple[Any, ...]],
    query_vector: list[float],
    top_k: int,
    filters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Rank the selected chunk_id, content, embedding and metadata rows."""
    query = np.array(query_vector, dtype=np.float32)
    query_norm = np.linalg.norm(query)
    if query.ndim != 1 or not np.isfinite(query).all() or not np.isfinite(query_norm):
        return []
    scored = []
    for chunk_id, content, embedding, metadata in rows:
        try:
            parsed_metadata = json.loads(metadata or "{}")
            if not isinstance(parsed_metadata, dict):
                continue
            if filters and any(
                key not in parsed_metadata or not _json_values_equal(parsed_metadata[key], expected)
                for key, expected in filters.items()
            ):
                continue
            vector = np.array(json.loads(embedding), dtype=np.float32)
            if vector.shape != query.shape or not np.isfinite(vector).all():
                continue
            denominator = float(query_norm * np.linalg.norm(vector))
            if not np.isfinite(denominator):
                continue
            score = float(np.dot(query, vector) / denominator) if denominator else 0.0
            if not np.isfinite(score):
                continue
            scored.append(
                {
                    "chunk_id": chunk_id,
                    "content": content,
                    "metadata": parsed_metadata,
                    "score": score,
                }
            )
        except RECOVERABLE_ERRORS:
            continue
    scored.sort(key=lambda row: row["score"], reverse=True)
    return scored[: max(top_k, 1)]


class SQLiteVectorStore(VectorStorePort):
    """基于 SQLite + Python 相似度计算的轻量向量存储。"""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        from app.db.bootstrap.guarded import enabled

        if enabled():
            if not Path(db_path).is_file():
                raise PermissionError("Excel index ownership migration is required")
            with self._get_conn() as conn:
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(excel_vector_indexes)")
                }
                if not {"owner_tenant", "owner_actor", "owner_mod"}.issubset(columns):
                    raise PermissionError("Excel index ownership migration is required")
        else:
            self._ensure_tables()

    def _get_conn(self):
        conn = connect_sqlite(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_tables(self) -> None:
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS excel_vector_indexes (
                    index_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    source_file TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS excel_vector_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    index_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY(index_id) REFERENCES excel_vector_indexes(index_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_excel_vector_chunks_index_id ON excel_vector_chunks(index_id)"
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(excel_vector_indexes)")}
            for column in ("owner_tenant", "owner_actor", "owner_mod"):
                if column not in columns:
                    # Unknown historical ownership remains NULL; never adopt it.
                    conn.execute(f"ALTER TABLE excel_vector_indexes ADD COLUMN {column} TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_excel_vector_owner "
                "ON excel_vector_indexes(owner_tenant,owner_actor,owner_mod)"
            )
            conn.commit()

    def create_or_update_index(
        self, index_id: str, name: str, source_file: str, *, owner: ExcelVectorOwner | None = None
    ) -> None:
        owner = require_excel_owner(owner)
        with self._get_conn() as conn:
            self._write_index(conn, index_id, name, source_file, time.time(), owner)
            conn.commit()

    @staticmethod
    def _write_index(
        conn, index_id: str, name: str, source_file: str, now: float, owner: ExcelVectorOwner
    ) -> None:
        result = conn.execute(
            """
            INSERT INTO excel_vector_indexes(index_id, name, source_file, created_at, updated_at,
                chunk_count, owner_tenant, owner_actor, owner_mod)
            VALUES(?, ?, ?, ?, ?, 0, ?, ?, ?)
            ON CONFLICT(index_id) DO UPDATE SET
                name=excluded.name,
                source_file=excluded.source_file,
                updated_at=excluded.updated_at
            WHERE owner_tenant=excluded.owner_tenant AND owner_actor=excluded.owner_actor
                AND owner_mod=excluded.owner_mod
            """,
            (index_id, name, source_file, now, now, *owner.values),
        )
        if result.rowcount != 1:
            raise PermissionError("Excel index ownership did not match")

    @staticmethod
    def _owned(conn, index_id: str, owner: ExcelVectorOwner) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM excel_vector_indexes WHERE index_id=? AND owner_tenant=? "
                "AND owner_actor=? AND owner_mod=?",
                (index_id, *owner.values),
            ).fetchone()
            is not None
        )

    def upsert_chunks(
        self, index_id: str, chunks: list[dict[str, Any]], *, owner: ExcelVectorOwner | None = None
    ) -> int:
        owner = require_excel_owner(owner)
        if not chunks:
            return 0
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._owned(conn, index_id, owner):
                raise PermissionError("Excel index ownership did not match")
            self._replace_chunks(conn, index_id, chunks, time.time())
            conn.commit()
        return len(chunks)

    @staticmethod
    def _replace_chunks(conn, index_id: str, chunks: list[dict[str, Any]], now: float) -> None:
        conn.execute("DELETE FROM excel_vector_chunks WHERE index_id = ?", (index_id,))
        for chunk in chunks:
            conn.execute(
                """
                INSERT INTO excel_vector_chunks(chunk_id, index_id, content, embedding, metadata, created_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk["chunk_id"],
                    index_id,
                    chunk["content"],
                    json.dumps(chunk["embedding"], ensure_ascii=False),
                    json.dumps(chunk.get("metadata", {}), ensure_ascii=False),
                    now,
                ),
            )
        conn.execute(
            """
            UPDATE excel_vector_indexes
            SET chunk_count = ?, updated_at = ?
            WHERE index_id = ?
            """,
            (len(chunks), now, index_id),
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
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._write_index(conn, index_id, name, source_file, now, owner)
            self._replace_chunks(conn, index_id, chunks, now)
            conn.commit()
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
        with self._get_conn() as conn:
            if not self._owned(conn, index_id, owner):
                raise PermissionError("Excel index ownership did not match")
            result = conn.execute(
                "SELECT c.chunk_id, c.content, c.embedding, c.metadata "
                "FROM excel_vector_chunks c JOIN excel_vector_indexes i ON i.index_id=c.index_id "
                "WHERE c.index_id=? AND i.owner_tenant=? AND i.owner_actor=? AND i.owner_mod=?",
                (index_id, *owner.values),
            )
            rows = result.fetchall()

        return rank_sqlite_vector_rows(rows, query_vector, top_k, filters)

    def list_indexes(self, *, owner: ExcelVectorOwner | None = None) -> list[dict[str, Any]]:
        owner = require_excel_owner(owner)
        with self._get_conn() as conn:
            result = conn.execute(
                """
                SELECT index_id, name, source_file, created_at, updated_at, chunk_count
                FROM excel_vector_indexes
                WHERE owner_tenant=? AND owner_actor=? AND owner_mod=?
                ORDER BY updated_at DESC
                """,
                owner.values,
            )
            rows = result.fetchall()
        return [dict(row) for row in rows]

    def delete_index(self, index_id: str, *, owner: ExcelVectorOwner | None = None) -> bool:
        owner = require_excel_owner(owner)
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not self._owned(conn, index_id, owner):
                return False
            conn.execute("DELETE FROM excel_vector_chunks WHERE index_id = ?", (index_id,))
            result = conn.execute(
                "DELETE FROM excel_vector_indexes WHERE index_id = ?", (index_id,)
            )
            conn.commit()
        return cast("bool", result.rowcount > 0)

    def read_index_receipt(
        self, index_id: str, *, owner: ExcelVectorOwner | None = None
    ) -> dict[str, Any] | None:
        owner = require_excel_owner(owner)
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT i.index_id,i.name,i.source_file,i.created_at,i.updated_at,i.chunk_count,"
                "c.chunk_id,c.content,c.metadata FROM excel_vector_indexes i "
                "LEFT JOIN excel_vector_chunks c ON c.index_id=i.index_id "
                "WHERE i.index_id=? AND i.owner_tenant=? AND i.owner_actor=? AND i.owner_mod=? "
                "ORDER BY c.chunk_id",
                (index_id, *owner.values),
            ).fetchall()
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
            {"content": row["content"], "metadata": json.loads(row["metadata"])}
            for row in rows
            if row["chunk_id"] is not None
        ]
        return receipt
