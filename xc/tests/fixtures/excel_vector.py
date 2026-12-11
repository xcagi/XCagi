"""Explicit test-owned sessions for pre-existing Excel algorithm/SQL unit cases."""

from functools import wraps

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def owned_excel_calls(monkeypatch, trusted_actor):
    from app.application.excel_vector_app_service import (
        ExcelVectorIngestApplicationService,
        ExcelVectorSearchApplicationService,
    )
    from app.domain.excel.vector_scope import ExcelVectorOwner
    from app.infrastructure.persistence.pg_vector_store import PgVectorStore
    from app.infrastructure.persistence.sqlite_vector_store import SQLiteVectorStore

    actor = trusted_actor(
        user_id=1,
        tenant_id=7,
        role="excel-unit-owner",
        permissions=[
            f"tool.excel_vector_index.{action}" for action in ("execute", "query", "list", "delete")
        ],
    )
    owner = ExcelVectorOwner("7", "1", "")

    def bind(cls, name, keyword, value):
        original = getattr(cls, name)

        @wraps(original)
        def call(self, *args, **kwargs):
            kwargs.setdefault(keyword, value)
            return original(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, call)

    for cls, methods in (
        (ExcelVectorIngestApplicationService, ("ingest_excel",)),
        (ExcelVectorSearchApplicationService, ("query", "list_indexes", "delete_index")),
    ):
        for method in methods:
            bind(cls, method, "runtime_context", actor.context)
    for cls in (SQLiteVectorStore, PgVectorStore):
        for method in (
            "create_or_update_index",
            "replace_index",
            "upsert_chunks",
            "query",
            "list_indexes",
            "delete_index",
        ):
            bind(cls, method, "owner", owner)
    return actor
