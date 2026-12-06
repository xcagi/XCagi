"""Separate consumers must share the first ERP write and never replay its Mod hook."""

import asyncio
import json
import multiprocessing
import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.db_base import Base
from app.db.models.shipment import ShipmentCreationReceipt, ShipmentRecord
from app.db.models.tenant import Tenant
from app.domain.context.current_request import owned_tenant_scope
from app.infrastructure.persistence.shipment_creation_receipt import admit_shipment_creation
from app.neuro_bus.events.events_base import NeuroEvent
from tests.test_services import test_purchase_service

shipment_engine = test_purchase_service.purchase_restart_engine


def receive(url, envelope, hooks_path, result_path, start=None, stop_before_hook=False):
    from app.application.shipment_app_service import ShipmentApplicationService
    from app.infrastructure.repositories.shipment_repository_impl import (
        SQLAlchemyShipmentRepository,
    )
    from app.neuro_bus.domains.shipment_domain_handlers import ShipmentDomainHandlers

    engine = create_engine(url)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    def hook(event, shipment):
        if stop_before_hook:
            os._exit(73)
        with open(hooks_path, "a") as log:
            log.write(f"{event}:{shipment.id}\n")

    event = NeuroEvent.from_dict(envelope, preserve_queue_identity=True)
    core = ShipmentApplicationService(SQLAlchemyShipmentRepository())
    with (
        patch("app.infrastructure.repositories.shipment_repository_impl.get_db", database),
        patch(
            "app.neuro_bus.domains.shipment_domain_handlers.get_shipment_application_service_core",
            return_value=core,
        ),
        patch("app.infrastructure.mods.hooks.trigger", hook),
    ):
        if start is not None:
            start.wait(30)
        result = asyncio.run(ShipmentDomainHandlers().handle_shipment_created(event))
    Path(result_path).write_text(json.dumps(result))
    engine.dispose()


def test_concurrent_restarted_consumers_reuse_source_record_and_refuse_conflicts(
    tmp_path, shipment_engine
):
    from app.domain.context.current_request import tenant_scope

    engine = shipment_engine
    url = engine.url.render_as_string(hide_password=False)
    Base.metadata.create_all(engine)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    with database() as db:
        db.add(Tenant(id=7, code="shipment7"))
    event = NeuroEvent(
        "shipment.created",
        {
            "unit_name": "company",
            "items": [{"product_name": "item", "quantity_kg": 2}],
            "task_id": "task",
        },
    )
    with owned_tenant_scope(7), patch("app.db.session.get_db", database):
        admit_shipment_creation(event.metadata.event_id, event.payload)
    original = event.to_dict()
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    hooks = tmp_path / "hooks"
    result_paths = [tmp_path / f"result{i}" for i in range(2)]
    workers = [
        ctx.Process(target=receive, args=(url, original, hooks, path, barrier))
        for path in result_paths
    ]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(45)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.kill()
                worker.join(5)
    results = [json.loads(path.read_text()) for path in result_paths]
    assert sorted(r["replayed"] for r in results) == [False, True], results
    assert results[0]["shipment"] == results[1]["shipment"]
    row_id = results[0]["shipment"]["id"]
    assert hooks.read_text().splitlines() == [f"shipment.created:{row_id}"]
    with owned_tenant_scope(7), database() as db:
        assert db.query(ShipmentRecord).one().id == row_id
        row = db.query(ShipmentCreationReceipt).one()
        assert row.shipment_id == row_id and row.tenant_id == 7
        assert json.loads(row.inputs) == event.payload

    def outcome(copy):
        receive(url, copy, hooks, result_paths[0])
        return json.loads(result_paths[0].read_text())

    with owned_tenant_scope(8):
        assert outcome(original)["reconciliation_required"]
    with tenant_scope(None):
        forged = NeuroEvent("shipment.created", {**event.payload, "tenant_id": 7})
        assert outcome(forged.to_dict())["reconciliation_required"]
        with owned_tenant_scope(7), database() as db:
            db.delete(db.get(ShipmentRecord, row_id))
        assert outcome(original)["reconciliation_required"]
        event.payload["unit_name"] = "another enterprise"
        assert outcome(event.to_dict())["reconciliation_required"]
    with owned_tenant_scope(7), database() as db:
        assert db.query(ShipmentRecord).count() == 0
        assert db.query(ShipmentCreationReceipt).one().shipment_id == row_id
    assert hooks.read_text().splitlines() == [f"shipment.created:{row_id}"]
    # A hard exit between the ERP commit and a downstream Mod does not justify
    # dispatching that hook again. Its external outcome remains unconfirmed.
    next_event = NeuroEvent("shipment.created", {**event.payload, "unit_name": "next company"})
    with owned_tenant_scope(7), patch("app.db.session.get_db", database):
        admit_shipment_creation(next_event.metadata.event_id, next_event.payload)
    worker = ctx.Process(
        target=receive, args=(url, next_event.to_dict(), hooks, result_paths[0], None, True)
    )
    worker.start()
    try:
        worker.join(45)
        assert worker.exitcode == 73
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(5)
    with tenant_scope(None):
        replay = outcome(next_event.to_dict())
        assert replay["success"] and replay["replayed"]
    with owned_tenant_scope(7), database() as db:
        assert db.query(ShipmentRecord).one().id == replay["shipment"]["id"]
    assert hooks.read_text().splitlines() == [f"shipment.created:{row_id}"]
    engine.dispose()


def test_http_receipt_checks_current_actor_permission_and_tenant(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.domain.context.current_request import tenant_scope
    from app.fastapi_routes.domains.shipment.shipment_orders import router

    engine = create_engine(f"sqlite:///{tmp_path}/http.db")
    Base.metadata.create_all(engine)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    with database() as db:
        db.add(Tenant(id=7, code="ship"))
    monkeypatch.setattr("app.db.session.get_db", database)
    user = SimpleNamespace(id=4, tenant_id=7, tier="enterprise", role="staff")
    permissions = {"shipment.view"}
    auth = SimpleNamespace(has_permission=lambda actor, code: code in permissions)

    def login(request):
        if request.headers.get("authorization") != "Bearer session":
            raise HTTPException(401)
        return user

    monkeypatch.setattr("app.infrastructure.auth.dependencies.get_logged_in_user", login)
    monkeypatch.setattr(
        "app.infrastructure.auth.business_scope_gate.resolve_session_user",
        lambda request: user if request.headers.get("authorization") else None,
    )
    monkeypatch.setattr("app.application.facades.session_facade.get_auth_service", lambda: auth)
    event = NeuroEvent(
        "shipment.created", {"unit_name": "a", "items": [{"product_name": "b", "quantity_kg": 1}]}
    )
    with owned_tenant_scope(7):
        admit_shipment_creation(event.metadata.event_id, event.payload)
    app = FastAPI()
    app.include_router(router)
    path = "/api/shipment/creation-receipts/" + event.metadata.event_id
    with tenant_scope(None), TestClient(app) as client:
        assert client.get(path).status_code == 401
        headers = {"authorization": "Bearer session"}
        received = client.get(path, headers=headers)
        assert received.status_code == 200, received.text
        assert received.json()["data"]["status"] == "issued"
        receive(str(engine.url), event.to_dict(), tmp_path / "http_hook", tmp_path / "http_result")
        posted = client.get(path, headers=headers).json()["data"]
        assert posted["status"] == "recorded"
        assert (
            posted["shipment_id"]
            == json.loads((tmp_path / "http_result").read_text())["shipment"]["id"]
        )
        user.tenant_id = 8
        assert client.get(path, headers=headers).status_code == 404
        user.tenant_id = 7
        permissions.clear()
        assert client.get(path, headers=headers).status_code == 403
    engine.dispose()


def test_migration_keeps_existing_shipments_unattributed_and_preserves_receipts(tmp_path):
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text

    filename = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/2026_12_06_shipment_create_receipts.py"
    )
    spec = importlib.util.spec_from_file_location("shipment_receipt_revision", filename)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE shipment_records (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO shipment_records(id) VALUES (1)")
        revision.op = Operations(MigrationContext.configure(conn))
        revision.upgrade()
        revision.upgrade()
        assert (
            conn.execute(
                text("SELECT creation_event_id FROM shipment_records WHERE id=1")
            ).scalar_one()
            is None
        )
        assert not conn.execute(text("SELECT event_id FROM shipment_creation_receipts")).first()
        conn.exec_driver_sql(
            "INSERT INTO shipment_creation_receipts VALUES ('evt',7,'digest','{}',NULL,NULL)"
        )
        revision.downgrade()
        assert (
            conn.execute(text("SELECT event_id FROM shipment_creation_receipts")).scalar_one()
            == "evt"
        )
    engine.dispose()
