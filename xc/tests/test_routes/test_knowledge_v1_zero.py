"""Tests for app.fastapi_routes.knowledge_v1."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.fastapi_routes.knowledge_v1 import (
    IngestRequest,
    QueryRequest,
)


class TestIngestRequest:
    """Tests for IngestRequest model."""

    def test_default_values(self) -> None:
        req = IngestRequest(text="hello")
        assert req.text == "hello"
        assert req.source == "default"
        assert req.chunk_strategy == "semantic"
        assert req.chunk_size == 500
        assert req.chunk_overlap == 50

    def test_custom_values(self) -> None:
        req = IngestRequest(
            text="hello",
            source="test_source",
            chunk_strategy="fixed",
            chunk_size=1000,
            chunk_overlap=100,
        )
        assert req.source == "test_source"
        assert req.chunk_strategy == "fixed"
        assert req.chunk_size == 1000
        assert req.chunk_overlap == 100


class TestQueryRequest:
    """Tests for QueryRequest model."""

    def test_default_values(self) -> None:
        req = QueryRequest(query="test query")
        assert req.query == "test query"
        assert req.top_k == 5
        assert req.include_citations is True

    def test_custom_values(self) -> None:
        req = QueryRequest(query="test", top_k=10, include_citations=False)
        assert req.top_k == 10
        assert req.include_citations is False


@pytest.mark.parametrize("fields", [{"chunk_size": 49}, {"chunk_size": 100, "chunk_overlap": 100}])
def test_fixed_window_rejected_before_ingestion(fields):
    with pytest.raises(ValidationError):
        IngestRequest(text="hello", chunk_strategy="fixed", **fields)
