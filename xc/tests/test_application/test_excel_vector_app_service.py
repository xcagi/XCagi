"""Tests for app.application.excel_vector_app_service."""

from __future__ import annotations

import os
import tempfile
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from app.application.excel_vector_app_service import (
    ExcelVectorIngestApplicationService,
    ExcelVectorSearchApplicationService,
    HashEmbedder,
    _default_vector_db_path,
)
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.excel_vector import owned_excel_calls as owned_excel_calls


# ---------------------------------------------------------------------------
# HashEmbedder
# ---------------------------------------------------------------------------
class TestHashEmbedder:
    @pytest.mark.parametrize(
        ("text", "coordinates"),
        [
            ("customer invoice payment", {5: 1, 19: 1, 32: -1}),
            (
                "库存 查询 产品",
                {2: 1, 14: 1, 20: -1, 23: -1, 28: 1, 33: -1, 41: -1, 47: 1, 51: -1, 59: 1, 61: -1},
            ),
        ],
    )
    def test_existing_persisted_vectors_remain_searchable(self, tmp_path, text, coordinates):
        from app.infrastructure.persistence.sqlite_vector_store import SQLiteVectorStore

        # Frozen legacy coordinates: an algorithm change must not silently invalidate stored indexes.
        legacy_vector = [coordinates.get(i, 0) / len(coordinates) ** 0.5 for i in range(64)]
        db_path = str(tmp_path / "legacy-vectors.db")
        store = SQLiteVectorStore(db_path)
        store.create_or_update_index("legacy", "Legacy index", "old.xlsx")
        store.upsert_chunks(
            "legacy", [{"chunk_id": "old", "content": text, "embedding": legacy_vector}]
        )
        reopened = SQLiteVectorStore(db_path)
        service = ExcelVectorSearchApplicationService(reopened, HashEmbedder(64))
        result = service.query("legacy", text)
        assert result["hits"][0]["content"] == text
        assert result["hits"][0]["score"] == pytest.approx(1.0)

    def test_dimensions_minimum_64(self):
        emb = HashEmbedder(dimensions=10)
        assert emb._dimensions == 64

    def test_embed_texts_returns_list_of_vectors(self):
        emb = HashEmbedder(dimensions=128)
        result = emb.embed_texts(["hello", "world"])
        assert len(result) == 2
        assert len(result[0]) == 128
        assert len(result[1]) == 128

    def test_embed_query_returns_vector(self):
        emb = HashEmbedder(dimensions=128)
        result = emb.embed_query("hello")
        assert len(result) == 128

    def test_empty_text_returns_zero_vector(self):
        emb = HashEmbedder(dimensions=64)
        result = emb.embed_query("")
        assert all(v == 0.0 for v in result)

    def test_none_text_returns_zero_vector(self):
        emb = HashEmbedder(dimensions=64)
        result = emb.embed_query(None)
        assert all(v == 0.0 for v in result)

    def test_normalized_vector(self):
        emb = HashEmbedder(dimensions=64)
        result = emb.embed_query("hello world")
        norm = sum(v * v for v in result) ** 0.5
        assert abs(norm - 1.0) < 1e-6

    def test_different_texts_different_vectors(self):
        emb = HashEmbedder(dimensions=64)
        v1 = emb.embed_query("hello")
        v2 = emb.embed_query("world")
        assert v1 != v2

    def test_cjk_tokenization(self):
        emb = HashEmbedder(dimensions=64)
        result = emb.embed_query("你好世界")
        assert any(v != 0.0 for v in result)

    def test_cjk_bigrams(self):
        emb = HashEmbedder(dimensions=64)
        result = emb.embed_query("你好世界测试")
        assert any(v != 0.0 for v in result)


# ---------------------------------------------------------------------------
# ExcelVectorIngestApplicationService
# ---------------------------------------------------------------------------
class TestExcelVectorIngestApplicationService:
    @pytest.fixture
    def mock_store(self):
        store = MagicMock()
        store.replace_index.side_effect = lambda **kwargs: len(kwargs["chunks"])
        return store

    @pytest.fixture
    def svc(self, mock_store):
        return ExcelVectorIngestApplicationService(
            vector_store=mock_store,
            embedder=HashEmbedder(dimensions=64),
        )

    def test_ingest_nonexistent_file(self, svc):
        result = svc.ingest_excel("/nonexistent/file.xlsx")
        assert result["success"] is False
        assert "不存在" in result["message"]

    def test_ingest_excel_file(self, svc, mock_store, tmp_path):
        # Create a simple Excel file
        df = pd.DataFrame({"型号": ["M1", "M2"], "名称": ["Widget", "Gadget"], "价格": [100, 200]})
        file_path = tmp_path / "test.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path), index_name="test-index")
        assert result["success"] is True
        assert result["chunk_count"] == 3
        assert result["source_file"] == "test.xlsx"

    def test_ingest_with_custom_index_id(self, svc, mock_store, tmp_path):
        df = pd.DataFrame({"col": ["val"]})
        file_path = tmp_path / "test.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path), index_id="custom-id")
        assert result["success"] is True
        assert result["index_id"] == "custom-id"

    def test_ingest_empty_excel(self, svc, mock_store, tmp_path):
        df = pd.DataFrame()
        file_path = tmp_path / "empty.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path))
        assert result["success"] is False
        assert "没有可索引" in result["message"]

    def test_ingest_uses_atomic_replace_index(self, svc, mock_store, tmp_path):
        df = pd.DataFrame({"col": ["val"]})
        file_path = tmp_path / "test.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path))
        assert result["success"] is True
        mock_store.replace_index.assert_called_once()


# ---------------------------------------------------------------------------
# _build_chunks (indirect via ingest)
# ---------------------------------------------------------------------------
class TestBuildChunks:
    @pytest.fixture
    def svc(self):
        store = MagicMock()
        store.replace_index.side_effect = lambda **kwargs: len(kwargs["chunks"])
        store.create_or_update_index = MagicMock()
        return ExcelVectorIngestApplicationService(
            vector_store=store,
            embedder=HashEmbedder(dimensions=64),
        )

    def test_builds_row_and_window_chunks(self, svc, tmp_path):
        df = pd.DataFrame(
            {
                "型号": ["M1", "M2", "M3"],
                "名称": ["W1", "W2", "W3"],
            }
        )
        file_path = tmp_path / "test.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path))
        assert result["success"] is True
        # 3 row chunks + 1 window chunk (3 rows fit in one window of 20)
        # replace_index received the complete chunk snapshot.

    def test_multiple_sheets(self, svc, tmp_path):
        with pd.ExcelWriter(str(tmp_path / "multi.xlsx")) as writer:
            pd.DataFrame({"A": [1, 2]}).to_excel(writer, sheet_name="Sheet1", index=False)
            pd.DataFrame({"B": [3, 4]}).to_excel(writer, sheet_name="Sheet2", index=False)

        result = svc.ingest_excel(str(tmp_path / "multi.xlsx"))
        assert result["success"] is True

    def test_chunk_window_size(self, tmp_path):
        store = MagicMock()
        store.replace_index.side_effect = lambda **kwargs: len(kwargs["chunks"])
        store.create_or_update_index = MagicMock()

        svc = ExcelVectorIngestApplicationService(
            vector_store=store,
            embedder=HashEmbedder(dimensions=64),
            chunk_window_size=2,
        )

        df = pd.DataFrame({"col": range(5)})
        file_path = tmp_path / "test.xlsx"
        df.to_excel(str(file_path), index=False)

        result = svc.ingest_excel(str(file_path))
        assert result["success"] is True

    def test_chunk_window_size_minimum(self):
        store = MagicMock()
        svc = ExcelVectorIngestApplicationService(
            vector_store=store,
            embedder=HashEmbedder(dimensions=64),
            chunk_window_size=1,  # below minimum of 5
        )
        assert svc._chunk_window_size == 5


# ---------------------------------------------------------------------------
# ExcelVectorSearchApplicationService
# ---------------------------------------------------------------------------
class TestExcelVectorSearchApplicationService:
    @pytest.fixture
    def mock_store(self):
        return MagicMock()

    @pytest.fixture
    def svc(self, mock_store):
        return ExcelVectorSearchApplicationService(
            vector_store=mock_store,
            embedder=HashEmbedder(dimensions=64),
        )

    def test_query_success(self, svc, mock_store):
        mock_store.query.return_value = [{"chunk_id": "c1", "content": "test", "score": 0.9}]
        result = svc.query("idx1", "search text")
        assert result["success"] is True
        assert result["hits"] is not None

    def test_query_missing_index_id(self, svc):
        result = svc.query("", "search text")
        assert result["success"] is False
        assert "index_id" in result["message"]

    def test_query_missing_query(self, svc):
        result = svc.query("idx1", "")
        assert result["success"] is False
        assert "query" in result["message"]

    def test_query_custom_top_k(self, svc, mock_store):
        mock_store.query.return_value = []
        result = svc.query("idx1", "search", top_k=10)
        assert result["success"] is True
        assert result["top_k"] == 10

    def test_list_indexes(self, svc, mock_store):
        mock_store.list_indexes.return_value = [{"index_id": "idx1", "name": "test"}]
        result = svc.list_indexes()
        assert result["success"] is True
        assert len(result["indexes"]) == 1

    def test_delete_index(self, svc, mock_store):
        mock_store.delete_index.return_value = True
        result = svc.delete_index("idx1")
        assert result["success"] is True

    def test_delete_index_not_found(self, svc, mock_store):
        mock_store.delete_index.return_value = False
        result = svc.delete_index("nonexistent")
        assert result["success"] is False


# ---------------------------------------------------------------------------
# _default_vector_db_path
# ---------------------------------------------------------------------------
class TestDefaultVectorDbPath:
    def test_uses_env_var(self, monkeypatch, tmp_path):
        env_path = os.path.join(tmp_path, "custom_vectors.db")
        monkeypatch.setenv("EXCEL_VECTOR_DB_PATH", env_path)
        result = _default_vector_db_path()
        assert result == env_path

    def test_default_path(self, monkeypatch):
        monkeypatch.delenv("EXCEL_VECTOR_DB_PATH", raising=False)
        with patch(
            "app.application.excel_vector_app_service.get_app_data_dir",
            return_value="/tmp/appdata",
        ):
            result = _default_vector_db_path()
        assert "vectors" in result
        assert "excel_vectors.db" in result

    def test_creates_parent_dir_from_env(self, monkeypatch, tmp_path):
        env_path = os.path.join(tmp_path, "subdir", "vectors.db")
        monkeypatch.setenv("EXCEL_VECTOR_DB_PATH", env_path)
        result = _default_vector_db_path()
        assert os.path.isdir(os.path.dirname(env_path))


@pytest.mark.parametrize("invalid", ["short", "mixed_dimension", "non_finite"])
def test_excel_index_replacement_rejects_incomplete_embeddings(tmp_path, invalid):
    from app.infrastructure.persistence.sqlite_vector_store import SQLiteVectorStore

    path = tmp_path / "vectors.db"
    old = tmp_path / "old.xlsx"
    new = tmp_path / "new.xlsx"
    pd.DataFrame({"item": ["old"]}).to_excel(old, index=False)
    pd.DataFrame({"item": ["new"]}).to_excel(new, index=False)
    store = SQLiteVectorStore(str(path))
    good = HashEmbedder(64)
    svc = ExcelVectorIngestApplicationService(store, good)
    assert svc.ingest_excel(str(old), index_id="scope")["success"]
    before = store.list_indexes()
    bad = MagicMock()
    vectors = good.embed_texts(["a", "b"])
    if invalid == "short":
        vectors = vectors[:1]
    elif invalid == "mixed_dimension":
        vectors[1] = [1.0]
    else:
        vectors[1][0] = float("nan")
    bad.embed_texts.return_value = vectors
    assert not ExcelVectorIngestApplicationService(store, bad).ingest_excel(
        str(new), index_id="scope"
    )["success"]
    reopened = SQLiteVectorStore(str(path))
    assert reopened.list_indexes() == before
    assert all("old" in row["content"] for row in reopened.query("scope", good.embed_query("old")))
    assert svc.ingest_excel(str(new), index_id="scope")["success"]
    assert all("new" in row["content"] for row in reopened.query("scope", good.embed_query("new")))
    assert reopened.delete_index("scope")
    with pytest.raises(PermissionError):
        SQLiteVectorStore(str(path)).query("scope", good.embed_query("new"))


def test_excel_index_replace_rolls_back_metadata_and_chunks(tmp_path):
    import sqlite3

    from app.infrastructure.persistence.sqlite_vector_store import SQLiteVectorStore

    path = str(tmp_path / "vectors.db")
    store = SQLiteVectorStore(path)
    old = {"chunk_id": "old", "content": "old", "embedding": [1.0, 0.0]}
    other = {"chunk_id": "other", "content": "other", "embedding": [1.0, 0.0]}
    store.replace_index("scope", "old name", "old.xlsx", [old])
    store.replace_index("other", "other", "other.xlsx", [other])
    before = store.list_indexes()
    with pytest.raises(sqlite3.IntegrityError):
        store.replace_index("scope", "new name", "new.xlsx", [other])
    reopened = SQLiteVectorStore(path)
    assert reopened.list_indexes() == before
    assert reopened.query("scope", [1.0, 0.0])[0]["chunk_id"] == "old"
    assert reopened.query("other", [1.0, 0.0])[0]["chunk_id"] == "other"


def test_excel_vector_filter_applies_before_top_k(tmp_path):
    from app.infrastructure.persistence.sqlite_vector_store import SQLiteVectorStore

    store = SQLiteVectorStore(str(tmp_path / "vectors.db"))
    store.replace_index(
        "scope",
        "scope",
        "source.xlsx",
        [
            {
                "chunk_id": "wrong",
                "content": "wrong",
                "embedding": [1.0, 0.0],
                "metadata": {"sheet": "A", "flag": 1},
            },
            {
                "chunk_id": "right",
                "content": "right",
                "embedding": [0.0, 1.0],
                "metadata": {"sheet": "B", "flag": True},
            },
        ],
    )
    hits = store.query("scope", [1.0, 0.0], top_k=1, filters={"sheet": "B"})
    assert hits[0]["chunk_id"] == "right"
    hits = store.query("scope", [1.0, 0.0], top_k=1, filters={"flag": True})
    assert hits[0]["chunk_id"] == "right"
    assert store.query("scope", [1.0, 0.0], filters={"sheet": "absent"}) == []


def test_excel_ingest_does_not_report_partial_store_receipt_as_success(tmp_path):
    path = tmp_path / "items.xlsx"
    pd.DataFrame({"item": ["new"]}).to_excel(path, index=False)
    store = MagicMock()
    store.replace_index.return_value = 1
    result = ExcelVectorIngestApplicationService(store, HashEmbedder(64)).ingest_excel(str(path))
    assert result["success"] is False
    assert result["chunk_count"] == 1


@pytest.fixture(autouse=True)
def _use_known_excel_fixture_owner(owned_excel_calls):
    """These synthetic algorithm fixtures have known ownership; legacy unknown rows use separate tests."""
    return owned_excel_calls
