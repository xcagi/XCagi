"""Tests for app.infrastructure.db.pool_sizing."""

from __future__ import annotations

import os

import pytest

from app.infrastructure.db.pool_sizing import (
    estimate_total_connections,
    pool_config_from_env,
    recommend_pool_for_pg,
)


class TestPoolConfigFromEnv:
    def test_default_values(self, monkeypatch):
        monkeypatch.delenv("XCAGI_DB_POOL_SIZE", raising=False)
        monkeypatch.delenv("XCAGI_DB_MAX_OVERFLOW", raising=False)
        result = pool_config_from_env()
        assert result["pool_size"] == 5
        assert result["max_overflow"] == 10

    def test_custom_values(self, monkeypatch):
        monkeypatch.setenv("XCAGI_DB_POOL_SIZE", "8")
        monkeypatch.setenv("XCAGI_DB_MAX_OVERFLOW", "15")
        result = pool_config_from_env()
        assert result["pool_size"] == 8
        assert result["max_overflow"] == 15


class TestEstimateTotalConnections:
    def test_basic_calculation(self):
        result = estimate_total_connections(pods=2, workers_per_pod=4, pool_size=5, max_overflow=10)
        assert result == 2 * 4 * (5 + 10)  # 120

    def test_single_pod_single_worker(self):
        result = estimate_total_connections(pods=1, workers_per_pod=1, pool_size=5, max_overflow=10)
        assert result == 15

    def test_zero_overflow(self):
        result = estimate_total_connections(pods=1, workers_per_pod=1, pool_size=5, max_overflow=0)
        assert result == 5


class TestRecommendPoolForPg:
    def test_basic_recommendation(self):
        result = recommend_pool_for_pg(
            pods=2, workers_per_pod=4, pg_max_connections=100, reserve=20
        )
        assert "pool_size" in result
        assert "max_overflow" in result
        assert result["pool_size"] >= 2
        assert result["max_overflow"] >= 2

    def test_small_pg_connections(self):
        result = recommend_pool_for_pg(pods=1, workers_per_pod=1, pg_max_connections=20, reserve=5)
        assert result["pool_size"] >= 2
        assert result["max_overflow"] >= 2

    def test_large_cluster(self):
        result = recommend_pool_for_pg(
            pods=10, workers_per_pod=8, pg_max_connections=200, reserve=30
        )
        assert result["pool_size"] >= 2
        assert result["max_overflow"] >= 2

    def test_reserve_equals_max(self):
        result = recommend_pool_for_pg(pods=1, workers_per_pod=1, pg_max_connections=20, reserve=20)
        # budget = max(1, 20-20) = 1
        assert "pool_size" in result


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("XCAGI_DB_POOL_SIZE", "0"),
        ("XCAGI_DB_POOL_SIZE", "-1"),
        ("XCAGI_DB_MAX_OVERFLOW", "-1"),
        ("XCAGI_DB_POOL_TIMEOUT_SEC", "0"),
    ],
)
def test_unbounded_or_invalid_pool_config_is_rejected(monkeypatch, name, value):
    from app.infrastructure.db.pool_sizing import queue_pool_options

    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        queue_pool_options()


def test_postgres_runtime_engine_honors_pool_budget(monkeypatch):
    from unittest.mock import Mock

    import app.db as db

    monkeypatch.setenv("XCAGI_DB_POOL_SIZE", "3")
    monkeypatch.setenv("XCAGI_DB_MAX_OVERFLOW", "0")
    monkeypatch.setenv("XCAGI_DB_POOL_TIMEOUT_SEC", "2")
    create = Mock()
    monkeypatch.setattr(db, "create_engine", create)
    db._create_engine_for_url("postgresql+psycopg://localhost/test")
    options = create.call_args.kwargs
    assert options["pool_size"] == 3
    assert options["max_overflow"] == 0
    assert options["pool_timeout"] == 2
    assert options["pool_pre_ping"] is True


def test_desktop_pool_exhaustion_is_bounded_and_recovers(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic

    from sqlalchemy import text
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from app.db import _create_engine_for_url

    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    monkeypatch.setenv("XCAGI_DB_POOL_SIZE", "1")
    monkeypatch.setenv("XCAGI_DB_MAX_OVERFLOW", "0")
    monkeypatch.setenv("XCAGI_DB_POOL_TIMEOUT_SEC", "1")
    engine = _create_engine_for_url(f"sqlite:///{tmp_path / 'pressure.db'}")

    def try_checkout():
        started = monotonic()
        with pytest.raises(PoolTimeout), engine.connect():
            pass
        return monotonic() - started

    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE proof (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO proof VALUES (1)"))
            with ThreadPoolExecutor(max_workers=3) as workers:
                waits = list(workers.map(lambda _: try_checkout(), range(3)))
            assert all(0.9 <= wait < 5 for wait in waits)
            assert engine.pool.checkedout() == 1
        assert engine.pool.checkedout() == 0
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM proof")).scalar_one() == 1
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()


def test_production_sync_read_and_write_borrow_runtime_pool(monkeypatch, tmp_path):
    from sqlalchemy import text

    import app.db as db
    from app.infrastructure.db import sync_engine

    url = f"sqlite:///{tmp_path / 'shared.db'}"
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("DATABASE_READ_URL", raising=False)
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setattr(db, "_get_database_url", lambda: url)
    monkeypatch.setattr(sync_engine, "get_database_url", lambda: url)
    monkeypatch.setattr(db, "_engine_cache", {})
    runtime = db.get_runtime_engine()
    try:
        assert sync_engine.get_sync_engine() is runtime
        assert sync_engine.get_read_sync_engine() is runtime
        original_pool = runtime.pool
        sync_engine.dispose_sync_engine()
        # Borrower cleanup must not dispose the authoritative pool.
        assert db.get_runtime_engine() is runtime
        assert runtime.pool is original_pool
        with runtime.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
        assert runtime.pool.checkedout() == 0
    finally:
        runtime.dispose()


def test_sync_url_password_rotation_is_not_equivalent():
    from app.infrastructure.db.sync_engine import _urls_equivalent

    assert not _urls_equivalent(
        "postgresql://u:old@localhost/db", "postgresql://u:new@localhost/db"
    )
