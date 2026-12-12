from __future__ import annotations

from pathlib import Path

from modstore_server import models_db
from modstore_server.db import db_base as base


def test_pytest_sqlite_flag_wins_over_production_database_url(
    tmp_path: Path,
    monkeypatch,
) -> None:
    db_path = tmp_path / "isolated.sqlite3"
    monkeypatch.setenv("MODSTORE_DB_PATH", str(db_path))
    monkeypatch.setenv("DATABASE_URL", "postgresql://production.invalid/modstore")
    monkeypatch.setenv("MODSTORE_PYTEST_USE_SQLITE", "1")

    expected = f"sqlite:///{db_path}"
    assert base.database_url() == expected
    assert models_db.database_url() == expected


def test_reuse_session_pool_for_same_postgres_config_and_replace_on_change(monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy.engine import URL

    # Engine construction is lazy. No connection is made to this test endpoint.
    compat = SimpleNamespace()
    monkeypatch.setattr(base, "_models_module", lambda: compat)
    for name in ("_engine", "_SessionFactory", "_compatibility_engine_override"):
        monkeypatch.setattr(base, name, None)
    monkeypatch.delenv("MODSTORE_PYTEST_USE_SQLITE", raising=False)
    url = URL.create(
        "postgresql+psycopg2",
        username="fixture",
        password="example@only",
        host="db.invalid",
        database="fixture",
        query={"options": "-csearch_path=one"},
    )
    monkeypatch.setenv("DATABASE_URL", url.render_as_string(hide_password=False))
    try:
        first = base.get_session_factory()
        engine = first.kw["bind"]
        pool = engine.pool
        for _ in range(10):
            assert base.get_session_factory() is first
            assert base.get_engine().pool is pool
        rotated = url.set(password="rotated@example")
        monkeypatch.setenv("DATABASE_URL", rotated.render_as_string(hide_password=False))
        second = base.get_session_factory()
        assert second is not first
        assert engine.pool is not pool
        assert second.kw["bind"].url == rotated
        changed = rotated.update_query_dict({"options": "-csearch_path=two"})
        monkeypatch.setenv("DATABASE_URL", changed.render_as_string(hide_password=False))
        assert base.get_session_factory() is not second
        assert base.get_engine().url == changed
        assert compat._engine is base.get_engine()
    finally:
        if base._engine is not None:
            base._engine.dispose()
