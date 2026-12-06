"""Read committed product replacements and their import receipts from a fresh connection."""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.db import session
from app.db.bootstrap.ingestion_tables import init_extract_logs_tables
from app.db.models.product import Product, UomCategory, UomUnit
from app.domain.context.current_request import tenant_scope
from app.domain.shared_services.product_import_service import ProductImportService
from app.fastapi_routes.domains.excel.excel_extract import import_products, router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

TAG = "__from_attendance_detail__"


@pytest.fixture(params=("sqlite", "postgresql"))
def catalog_engine(tmp_path, request):
    if request.param == "sqlite":
        engine = create_engine(f"sqlite:///{tmp_path / 'products.sqlite'}")
        try:
            yield engine
        finally:
            engine.dispose()
        return

    url = os.environ.get("XCAGI_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires the dedicated PostgreSQL test database")
    target = make_url(url)
    if target.get_backend_name() != "postgresql" or not (target.database or "").endswith("_test"):
        pytest.fail("product import tests require a dedicated PostgreSQL _test database")
    schema = "product_import_" + uuid4().hex
    server = create_engine(url)
    with server.begin() as db:
        db.exec_driver_sql(f"CREATE SCHEMA {schema}")
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema}"})
    try:
        yield engine
    finally:
        engine.dispose()
        with server.begin() as db:
            db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        server.dispose()


@pytest.fixture
def catalog(catalog_engine, monkeypatch):
    engine = catalog_engine
    for model in (UomCategory, UomUnit, Product):
        model.__table__.create(engine)
    init_extract_logs_tables(engine)
    monkeypatch.setattr(session, "SessionLocal", sessionmaker(bind=engine))
    with tenant_scope(7), session.get_db() as db:
        db.add_all([Product(name="Old", description=TAG), Product(name="Catalog")])
    with tenant_scope(8), session.get_db() as db:
        db.add(Product(name="Other", description=TAG))
    with tenant_scope(7):
        yield engine


def post_and_read(engine, rows, replace=True):
    response = import_products(
        {"data": rows, "options": {"replace_attendance_detail_tagged": replace}}
    )
    body = json.loads(response.body)
    with engine.connect() as db:
        names = db.execute(text("SELECT name FROM products ORDER BY name")).scalars().all()
        receipt = db.execute(
            text(
                "SELECT status, imported_rows, skipped_rows, failed_rows FROM extract_logs WHERE id=:id"
            ),
            {"id": body["log_id"]},
        ).one()
    assert tuple(receipt[1:]) == (body["imported"], body["skipped"], body["failed"])
    return response.status_code, body, names, receipt.status


def test_import_hook_observes_committed_rows_and_skips_failed_replacement(catalog, monkeypatch):
    from app.di.registry import ServiceContainer
    from app.infrastructure.mods import hooks

    calls = []

    def record(event_name, **payload):
        with catalog.connect() as db:
            names = db.execute(text("SELECT name FROM products ORDER BY name")).scalars().all()
        calls.append((event_name, payload, names))

    monkeypatch.setattr(hooks, "trigger", record)
    service = ServiceContainer().product_import_service
    rows = [{"product_name": "New", "remark": TAG}]
    result = service.import_data(rows, replace_attendance_detail_tagged=True)
    assert result["imported"] == 1
    assert calls == [
        ("product.imported", {"count": 1, "products": rows}, ["Catalog", "New", "Other"])
    ]
    duplicate_rows = [
        {"product_name": name, "product_code": "SAME-SKU", "remark": TAG}
        for name in ("One", "Two")
    ]
    failed = service.import_data(duplicate_rows, replace_attendance_detail_tagged=True)
    assert failed["error"] == "product_import_failed"
    assert failed["imported"] == 0
    assert len(calls) == 1
    with catalog.connect() as db:
        assert db.execute(text("SELECT name FROM products ORDER BY name")).scalars().all() == [
            "Catalog",
            "New",
            "Other",
        ]


def test_replacement_commits_once_and_can_be_repeated(catalog):
    for _ in range(2):
        status, body, names, log = post_and_read(catalog, [{"product_name": "New", "remark": TAG}])
        assert (status, body["success"], body["imported"], log) == (200, True, 1, "completed")
        assert names == ["Catalog", "New", "Other"]


@pytest.mark.parametrize(
    "rows", [[{"unit_price": -1}], [{"product_name": "New"}, {"unit_price": -1}]]
)
def test_invalid_replacement_preserves_previous_snapshot(catalog, rows):
    status, body, names, log = post_and_read(catalog, rows)
    assert (status, body["success"], body["imported"], body["failed"], log) == (
        422,
        False,
        0,
        len(rows),
        "failed",
    )
    assert names == ["Catalog", "Old", "Other"]


def test_all_skipped_rows_preserve_previous_snapshot(catalog):
    status, body, names, log = post_and_read(catalog, [{"product_name": "Catalog"}])
    assert (status, body["imported"], body["skipped"], log) == (200, 0, 1, "completed")
    assert names == ["Catalog", "Old", "Other"]


@pytest.mark.parametrize("replace", [False, True])
def test_failed_database_commit_matches_persisted_log(catalog, replace):
    rows = [
        {"product_name": name, "product_code": "SAME-SKU", "remark": TAG} for name in ("One", "Two")
    ]
    status, body, names, log = post_and_read(catalog, rows, replace)
    assert (status, body["success"], body["imported"], body["failed"], log) == (
        500,
        False,
        0,
        2,
        "failed",
    )
    assert names == ["Catalog", "Old", "Other"]


def test_regular_import_keeps_partial_validation_contract(catalog):
    status, body, names, log = post_and_read(
        catalog, [{"product_name": "New"}, {"unit_price": -1}], False
    )
    assert (status, body["success"], body["imported"], body["failed"], log) == (
        200,
        True,
        1,
        1,
        "partial",
    )
    assert names == ["Catalog", "New", "Old", "Other"]


def test_explicit_false_text_does_not_request_replacement(catalog):
    status, body, names, log = post_and_read(catalog, [{"product_name": "New"}], "false")
    assert (status, body["imported"], log) == (200, 1, "completed")
    assert names == ["Catalog", "New", "Old", "Other"]


def test_authorized_product_http_import_returns_original_failure_receipt(
    trusted_actor, monkeypatch
):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    admin = trusted_actor(tenant_id=None, role="admin", tier="admin", permissions=["product.edit"])
    engine = admin.factory.kw["bind"]
    init_extract_logs_tables(engine)
    with admin.factory.begin() as db:
        db.add(Product(tenant_id=7, name="Old", description=TAG))
    api = FastAPI()
    api.include_router(router)
    with TestClient(api, headers=admin.headers) as client:
        response = client.post(
            "/api/excel/data/import/products",
            json={
                "data": [{"unit_price": -1}],
                "options": {"replace_attendance_detail_tagged": True},
            },
        )
    assert response.status_code == 422
    receipt = response.json()
    assert receipt["success"] is False and receipt["imported"] == 0
    with engine.connect() as db:
        assert db.execute(text("SELECT name FROM products")).scalars().all() == ["Old"]
        assert db.execute(
            text("SELECT status, imported_rows, failed_rows FROM extract_logs WHERE id=:id"),
            {"id": receipt["log_id"]},
        ).one() == ("failed", 0, 1)


def test_competing_replacements_leave_only_the_last_committed_roster(catalog):
    first_deleted = threading.Event()
    second_started = threading.Event()
    release = threading.Event()
    worker = threading.local()
    second_pid = []
    is_postgresql = catalog.dialect.name == "postgresql"

    @event.listens_for(catalog, "after_cursor_execute")
    def pause_first_writer(conn, cursor, statement, parameters, context, executemany):
        if getattr(worker, "name", None) == "First" and statement.startswith(
            "DELETE FROM products"
        ):
            first_deleted.set()
            assert release.wait(15)

    @event.listens_for(catalog, "before_cursor_execute")
    def observe_second_writer(conn, cursor, statement, parameters, context, executemany):
        if getattr(worker, "name", None) == "Second" and not second_started.is_set():
            if is_postgresql:
                second_pid.append(conn.connection.driver_connection.info.backend_pid)
            second_started.set()

    def replace(name):
        worker.name = name
        with tenant_scope(7):
            return ProductImportService().import_data(
                [{"product_name": name, "remark": TAG}], replace_attendance_detail_tagged=True
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(replace, "First")
        try:
            assert first_deleted.wait(10)
            second = pool.submit(replace, "Second")
            assert second_started.wait(10)
            if is_postgresql:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    with catalog.connect() as db:
                        waiting = db.scalar(
                            text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"),
                            {"pid": second_pid[0]},
                        )
                    if waiting == "Lock":
                        break
                    time.sleep(0.02)
                else:
                    pytest.fail("second PostgreSQL writer did not contend for the snapshot")
        finally:
            release.set()
        assert first.result()["imported"] == second.result()["imported"] == 1
    with catalog.connect() as db:
        assert db.execute(text("SELECT name FROM products ORDER BY name")).scalars().all() == [
            "Catalog",
            "Other",
            "Second",
        ]
