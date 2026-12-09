"""Scheduler projection recovery across independent PostgreSQL API processes."""

import multiprocessing
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from modstore_server import models, scheduler_runtime
from modstore_server.db.scheduler_ops import JobHealth, JobRun, SchedulerHealthCheckpoint


def _engine(url, schema):
    return create_engine(url, connect_args={"options": f"-csearch_path={schema}"})


@pytest.fixture
def postgres_ledger(monkeypatch):
    url = os.environ.get("MODSTORE_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set MODSTORE_TEST_POSTGRES_URL for isolated PostgreSQL acceptance")
    admin = create_engine(url)
    schema = f"scheduler_test_{uuid4().hex}"
    assert admin.dialect.name == "postgresql"
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = _engine(url, schema)
    try:
        for model in (JobRun, JobHealth, SchedulerHealthCheckpoint):
            model.__table__.create(engine)
        factory = sessionmaker(bind=engine)
        monkeypatch.setattr(models, "get_session_factory", lambda: factory)
        with factory.begin() as db:
            db.add(JobRun(job_id="daily", status="success", started_at=datetime.now(UTC)))
        yield url, schema, engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _cold_reader(url, schema, barrier, results):
    engine = _engine(url, schema)
    factory = sessionmaker(bind=engine)
    models.get_session_factory = lambda: factory

    @event.listens_for(engine, "after_cursor_execute")
    def both_readers_started_rebuilding(_conn, _cursor, sql, _params, _context, _many):
        if sql.startswith("DELETE FROM scheduler_job_health"):
            barrier.wait(timeout=45)

    try:
        body = scheduler_runtime.get_runtime_status()
        results.put((body["ok"], [(row["job_id"], row["last_run_id"]) for row in body["jobs"]]))
    finally:
        engine.dispose()


def test_first_readers_accept_only_a_committed_rebuild(postgres_ledger):
    url, schema, engine = postgres_ledger
    method = "fork" if "fork" in multiprocessing.get_all_start_methods() else "spawn"
    context = multiprocessing.get_context(method)
    gate, results = context.Barrier(2), context.Queue()
    readers = [
        context.Process(target=_cold_reader, args=(url, schema, gate, results)) for _ in range(2)
    ]
    try:
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(90)
            assert reader.exitcode == 0
        assert [results.get(timeout=5) for _ in readers] == [(True, [("daily", 1)])] * 2
    finally:
        for reader in readers:
            if reader.is_alive():
                reader.terminate()
                reader.join(5)
        results.close()
    with sessionmaker(bind=engine)() as db:
        assert db.query(JobRun).count() == db.query(JobHealth).one().total_runs == 1
        assert db.get(SchedulerHealthCheckpoint, 1).summarized_through_id == 1


def test_missing_relation_and_read_only_rebuild_retain_distinct_server_codes(
    postgres_ledger, caplog
):
    _, _, engine = postgres_ledger
    with engine.begin() as conn:
        JobHealth.__table__.drop(conn)
    missing = scheduler_runtime.get_runtime_status()
    assert missing["summary"] == {"error": "runtime_status_unavailable"}
    assert "stage=reconcile_health sqlstate=42P01" in caplog.text
    with engine.begin() as conn:
        JobHealth.__table__.create(conn)

    def read_only(connection):
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")

    event.listen(engine, "begin", read_only)
    try:
        denied = scheduler_runtime.get_runtime_status()
    finally:
        event.remove(engine, "begin", read_only)
    assert denied["ok"] is False and denied["jobs"] == []
    assert denied["summary"] == missing["summary"]
    assert "stage=reconcile_health sqlstate=25006" in caplog.text
    assert scheduler_runtime.get_runtime_status()["ok"]


def test_duplicate_without_committed_checkpoint_stays_failed(postgres_ledger, caplog):
    _, _, engine = postgres_ledger
    # Inject the exact PostgreSQL diagnostic from a duplicate primary key, but
    # no other worker committed a checkpoint. The read must continue to fail.
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE FUNCTION inject_unique() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE unique_violation USING TABLE = 'scheduler_job_health',
                    CONSTRAINT = 'scheduler_job_health_pkey', MESSAGE = 'private_driver_text';
            END $$
        """)
        conn.exec_driver_sql(
            "CREATE TRIGGER inject_unique BEFORE INSERT ON scheduler_job_health "
            "FOR EACH ROW EXECUTE FUNCTION inject_unique()"
        )
    body = scheduler_runtime.get_runtime_status()
    assert body["ok"] is False and body["summary"] == {"error": "runtime_status_unavailable"}
    assert "stage=reconcile_health sqlstate=23505" in caplog.text
    assert "private_driver_text" not in caplog.text
