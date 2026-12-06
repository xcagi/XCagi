"""Same URL, one runtime pool; borrowers never own disposal."""

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text

import app.db as db
from app.infrastructure.database.database_manager import DatabaseManager
from app.infrastructure.persistence.pg_vector_store import PgVectorStore
from app.infrastructure.persistence.user_memory_vector_store import PgUserMemoryVectorStore
from app.infrastructure.rag.dataset_vector_index import DatasetVectorPgIndex


def test_same_url_borrowers_share_pool_after_refresh(monkeypatch, tmp_path):
    url = f"sqlite:///{tmp_path / 'shared.sqlite3'}"
    other_url = f"sqlite:///{tmp_path / 'other.sqlite3'}"
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    monkeypatch.setattr(db, "_engine_cache", {})
    monkeypatch.setattr(db, "_session_local_cache", {})
    monkeypatch.setattr(db, "_get_database_url", lambda *args: url)
    # This checks connection ownership with real SQLite transactions, not pgvector DDL.
    for cls in (PgVectorStore, PgUserMemoryVectorStore, DatasetVectorPgIndex):
        monkeypatch.setattr(cls, "_ensure_tables", lambda self: None)
    manager = DatabaseManager(url)
    stores = [PgVectorStore(url), PgUserMemoryVectorStore(url), DatasetVectorPgIndex(url)]
    try:
        runtime = db.get_runtime_engine()
        assert db.get_engine() is runtime
        assert manager.get_engine() is runtime
        assert manager.get_session_factory().kw["bind"] is runtime
        assert all(store._engine is runtime for store in stores)
        pool = runtime.pool
        with ThreadPoolExecutor(max_workers=8) as workers:
            engines = list(workers.map(lambda _: db._get_engine_for_url(url), range(32)))
        assert all(engine is runtime for engine in engines)
        assert db._get_engine_for_url(other_url) is not runtime
        with manager.get_session() as session:
            session.execute(text("CREATE TABLE proof (value INTEGER)"))
            session.execute(text("INSERT INTO proof VALUES (42)"))
        manager.dispose()
        assert runtime.pool is pool
        assert pool.checkedout() == 0
        db.close_old_connections()
        refreshed = db.get_runtime_engine()
        assert refreshed is not runtime
        assert manager.get_engine() is refreshed
        assert all(store._engine is refreshed for store in stores)
        with refreshed.connect() as conn:
            assert conn.execute(text("SELECT value FROM proof")).scalar_one() == 42
        assert refreshed.pool.checkedout() == 0
    finally:
        db.close_old_connections()


def test_different_credentials_do_not_share_cache_keys():
    first = "postgresql+psycopg://user:old@localhost/database"
    second = "postgresql+psycopg://user:new@localhost/database"
    assert db._database_url_cache_key(first) != db._database_url_cache_key(second)


def test_bootstrap_explicit_url_borrows_runtime_pool(monkeypatch, tmp_path):
    from app.db.init_db import _engine_selection

    url = f"sqlite:///{tmp_path / 'bootstrap.sqlite3'}"
    other_url = f"sqlite:///{tmp_path / 'other.sqlite3'}"
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    monkeypatch.setattr(db, "_engine_cache", {})
    monkeypatch.setattr(db, "_session_local_cache", {})
    monkeypatch.setattr(db, "_get_database_url", lambda *args: url)

    try:
        selection = _engine_selection()
        runtime = db.get_runtime_engine()
        assert selection.for_auth(None, url) is runtime
        assert selection.for_columns(None, url, purpose="test") is runtime
        assert selection.required(None, url) is runtime
        other = selection.required(None, other_url)
        assert other is not runtime
        assert other is db._get_engine_for_url(other_url)
        assert len(db._engine_cache) == 2
        with selection.required(None, url).begin() as connection:
            connection.execute(text("CREATE TABLE proof (value INTEGER)"))
            connection.execute(text("INSERT INTO proof VALUES (42)"))
        assert runtime.pool.checkedout() == 0
        db.close_old_connections()
        refreshed = db.get_runtime_engine()
        assert selection.for_auth(None, url) is refreshed
        assert refreshed is not runtime
        with refreshed.connect() as connection:
            assert connection.execute(text("SELECT value FROM proof")).scalar_one() == 42
        assert refreshed.pool.checkedout() == 0
    finally:
        db.close_old_connections()
