from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable
from typing import Any, cast

import numpy as np

from app.domain.excel.ports import VectorStorePort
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
        self._ensure_tables()

    def _get_conn(self):
        conn = connect_sqlite(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_tables(self) -> None:
        with self._get_conn() as conn:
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
            conn.commit()

    def create_or_update_index(self, index_id: str, name: str, source_file: str) -> None:
        with self._get_conn() as conn:
            self._write_index(conn, index_id, name, source_file, time.time())
            conn.commit()

    @staticmethod
    def _write_index(conn, index_id: str, name: str, source_file: str, now: float) -> None:
        conn.execute(
            """
            INSERT INTO excel_vector_indexes(index_id, name, source_file, created_at, updated_at, chunk_count)
            VALUES(?, ?, ?, ?, ?, 0)
            ON CONFLICT(index_id) DO UPDATE SET
                name=excluded.name,
                source_file=excluded.source_file,
                updated_at=excluded.updated_at
            """,
            (index_id, name, source_file, now, now),
        )

    def upsert_chunks(self, index_id: str, chunks: list[dict[str, Any]]) -> int:
        if not chunks:
            return 0
        with self._get_conn() as conn:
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
        self, index_id: str, name: str, source_file: str, chunks: list[dict[str, Any]]
    ) -> int:
        if not chunks:
            raise ValueError("Cannot publish an empty Excel index")
        now = time.time()
        with self._get_conn() as conn:
            self._write_index(conn, index_id, name, source_file, now)
            self._replace_chunks(conn, index_id, chunks, now)
            conn.commit()
        return len(chunks)

    def query(
        self,
        index_id: str,
        query_vector: list[float],
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        with self._get_conn() as conn:
            result = conn.execute(
                "SELECT chunk_id, content, embedding, metadata FROM excel_vector_chunks WHERE index_id = ?",
                (index_id,),
            )
            rows = result.fetchall()

        return rank_sqlite_vector_rows(rows, query_vector, top_k, filters)

    def list_indexes(self) -> list[dict[str, Any]]:
        with self._get_conn() as conn:
            result = conn.execute(
                """
                SELECT index_id, name, source_file, created_at, updated_at, chunk_count
                FROM excel_vector_indexes
                ORDER BY updated_at DESC
                """
            )
            rows = result.fetchall()
        return [dict(row) for row in rows]

    def delete_index(self, index_id: str) -> bool:
        with self._get_conn() as conn:
            conn.execute("DELETE FROM excel_vector_chunks WHERE index_id = ?", (index_id,))
            result = conn.execute(
                "DELETE FROM excel_vector_indexes WHERE index_id = ?", (index_id,)
            )
            conn.commit()
        return cast("bool", result.rowcount > 0)
