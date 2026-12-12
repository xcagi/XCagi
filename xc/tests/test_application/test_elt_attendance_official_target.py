"""Approved ELT rows must be visible and reversible through the installed Mod."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.application.elt.errors import EltError
from app.application.elt.service_support import dump_json, load_json
from app.db.models.elt import EltRun, EltRunRow
from app.db.models.user import User
from tests.test_application.test_etl_attendance_confirmation import (
    approve,
    snapshot,
)
from tests.test_application.test_etl_attendance_confirmation import (
    attendance_store as attendance_store,
)
from tests.test_application.test_etl_attendance_confirmation import (
    preview_store as preview_store,
)


def _client(store, monkeypatch, account=7):
    def current_user(request):
        with store.factory() as db:
            user = db.get(User, account)
            return SimpleNamespace(
                id=user.id,
                tenant_id=user.tenant_id,
                username=user.username,
                is_active=user.is_active,
                market_user_id=user.market_user_id,
            )

    monkeypatch.setattr("app.infrastructure.auth.dependencies.resolve_session_user", current_user)
    router = APIRouter(prefix="/api/mod/attendance-industry")
    import_module("mods.system.attendance-industry.backend.management_routes").register(
        router, logger=logging.getLogger(__name__), get_database_path=lambda: store.attendance_db
    )
    app = FastAPI()
    app.include_router(router)
    from app.mod_sdk import hrm_workspace

    monkeypatch.setattr(hrm_workspace, "get_logged_in_user", current_user)
    monkeypatch.setattr(hrm_workspace, "authorized_install", lambda request, mod_id: None)
    import_module("mods.system.xcagi-hrm.backend.blueprints").register_fastapi_routes(
        app, "xcagi-hrm"
    )
    return TestClient(app)


def _names(client):
    result = client.get("/api/mod/attendance-industry/employees")
    assert result.status_code == 200
    return [row["employee_name"] for row in result.json()["data"]["items"]]


def _execute(store):
    approve(store, snapshot(store, store.run_id)["preview_revision"])
    store.executor.futures[-1].result(timeout=10)
    return snapshot(store, store.run_id)


def test_formal_mod_reads_same_approved_batch_and_rollback_preserves_other_rows(
    attendance_store, monkeypatch
):
    store = attendance_store
    legacy = store.attendance_db.with_name("taiyangniao-pro.db")
    with sqlite3.connect(legacy) as conn:
        conn.execute("CREATE TABLE historical_owner_unknown (name TEXT)")
        conn.execute("INSERT INTO historical_owner_unknown VALUES ('historical')")
    historical = legacy.read_bytes()
    with _client(store, monkeypatch) as client:
        assert (
            client.post(
                "/api/mod/attendance-industry/employees", json={"employee_name": "MANUAL"}
            ).status_code
            == 200
        )
        current = _execute(store)
        assert current["status"] == "completed"
        assert set(_names(client)) == {"MANUAL", "SYNTHETIC-KEEP", "SYNTHETIC-EXCLUDE"}
        with store.factory() as db:
            run = db.get(EltRun, store.run_id)
            receipt = load_json(run.receipt_json, {})
            assert receipt["target_binding"]["tenant_id"] == 1
            assert receipt["target_binding"]["owner_user_id"] == 7
            assert receipt["db_path"] == str(store.attendance_db)
            assert len(receipt["row_receipts"]) == 2
            assert all(row["entities"] for row in receipt["row_receipts"])
            store.service.rollback(db, run_id=store.run_id, owner_user_id=7)
        assert _names(client) == ["MANUAL"]
    assert legacy.read_bytes() == historical
    with sqlite3.connect(store.attendance_db) as conn:
        assert conn.execute("SELECT rolled_back FROM attendance_elt_receipts").fetchall() == [(1,)]
        assert conn.execute("SELECT COUNT(*) FROM attendance_import_batches").fetchone()[0] == 0


def test_bound_account_keeps_roster_after_rename_and_reused_username_cannot_claim_it(
    attendance_store, monkeypatch
):
    store = attendance_store
    assert _execute(store)["status"] == "completed"
    with store.factory() as db:
        db.get(User, 7).username = "renamed-owner"
        db.commit()
        db.get(User, 8).username = "isolated-7"
        db.commit()
    with _client(store, monkeypatch, 7) as client:
        assert len(_names(client)) == 2
        response = client.get("/api/mod/xcagi-hrm/employees")
        assert response.status_code == 200 and response.json()["data"]["total"] == 2
    with _client(store, monkeypatch, 8) as client:
        assert _names(client) == []
        assert client.get("/api/mod/xcagi-hrm/employees").status_code == 403
        assert (
            client.post(
                "/api/mod/attendance-industry/employees", json={"employee_name": "DENIED"}
            ).status_code
            == 401
        )


@pytest.mark.parametrize("change", ["account", "target_version", "target_path"])
def test_confirmation_freezes_stable_account_and_installed_target(
    attendance_store, monkeypatch, change
):
    from app.application.elt import attendance_target_store as attendance_target

    store = attendance_store
    revision = snapshot(store, store.run_id)["preview_revision"]
    if change == "account":
        with store.factory() as db:
            db.get(User, 7).username = "renamed-before-confirmation"
            db.commit()
    else:
        target = attendance_target.installed_target()
        target["mod_version" if change == "target_version" else "db_path"] += "-changed"
        monkeypatch.setattr(attendance_target, "installed_target", lambda: target)
    with pytest.raises(EltError):
        approve(store, revision)
    with sqlite3.connect(store.attendance_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM attendance_employees").fetchone()[0] == 0


def _interrupt_after_target_commit(store, monkeypatch):
    def missing_output(*args, **kwargs):
        raise EltError("ELT_OUTPUT_MISSING", "injected output interruption")

    with monkeypatch.context() as fault:
        fault.setattr("app.application.elt.attendance_pipeline._write_output", missing_output)
        approve(store, snapshot(store, store.run_id)["preview_revision"])
        store.executor.futures[-1].result(timeout=10)
        with store.factory() as db:
            assert db.get(EltRun, store.run_id).status == "outcome_unknown"


def test_original_committed_receipt_recovers_without_replaying_any_target_write(
    attendance_store, monkeypatch
):
    store = attendance_store
    _interrupt_after_target_commit(store, monkeypatch)
    before = hashlib.sha256(store.attendance_db.read_bytes()).hexdigest()
    current = snapshot(store, store.run_id)
    assert current["status"] == "completed" and current["summary"]["executed"] == 2
    assert hashlib.sha256(store.attendance_db.read_bytes()).hexdigest() == before


def test_concurrent_original_receipt_readback_keeps_winners_download_immutable(
    attendance_store, monkeypatch
):
    from app.application.elt import service_history

    store = attendance_store
    _interrupt_after_target_commit(store, monkeypatch)
    original_finish = service_history.finish_output
    barrier = Barrier(2)
    produced = []

    def concurrent_output(*args, **kwargs):
        barrier.wait(timeout=10)
        result = original_finish(*args, **kwargs)
        produced.append(result["output_path"])
        return result

    monkeypatch.setattr(service_history, "finish_output", concurrent_output)
    before = store.attendance_db.read_bytes()

    def readback():
        from app.infrastructure.tenant_scope import tenant_scope

        with tenant_scope(1), store.factory() as db:
            return store.service.get_run(db, run_id=store.run_id, owner_user_id=7)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: readback(), range(2)))
    assert all(result["status"] == "completed" for result in results)
    assert len(set(produced)) == 2
    assert store.attendance_db.read_bytes() == before
    with store.factory() as db:
        receipt = load_json(db.get(EltRun, store.run_id).receipt_json, {})
    assert receipt["output_path"] in produced
    assert (
        hashlib.sha256(Path(receipt["output_path"]).read_bytes()).hexdigest() == receipt["sha256"]
    )
    assert sum(Path(path).is_file() for path in produced) == 1


def test_rollback_refuses_formal_roster_order_references(attendance_store, monkeypatch):
    store = attendance_store
    assert _execute(store)["status"] == "completed"
    with _client(store, monkeypatch) as client:
        listing = client.get("/api/mod/attendance-industry/employees").json()["data"]
        employee = listing["items"][0]["id"]
        assert (
            client.post(
                f"/api/mod/attendance-industry/employees/{employee}/move",
                json={"position": 2, "revision": listing["order_revision"]},
            ).status_code
            == 200
        )
    before = store.attendance_db.read_bytes()
    with store.factory() as db, pytest.raises(EltError):
        store.service.rollback(db, run_id=store.run_id, owner_user_id=7)
    assert store.attendance_db.read_bytes() == before
    with _client(store, monkeypatch) as client:
        assert len(_names(client)) == 2
    with store.factory() as db:
        receipt = load_json(db.get(EltRun, store.run_id).receipt_json, {})
        assert Path(receipt["output_path"]).is_file()
        assert all(
            row.execution_status == "success"
            for row in db.query(EltRunRow).filter_by(run_id=store.run_id)
        )


def test_committed_rollback_receipt_recovers_without_deleting_again(attendance_store, monkeypatch):
    from app.application.elt import attendance_target_store

    store = attendance_store
    assert _execute(store)["status"] == "completed"
    original = attendance_target_store.rollback_rows

    def lost_ack(*args, **kwargs):
        original(*args, **kwargs)
        raise EltError("ELT_TEST_ACK_LOST", "injected interruption after rollback commit")

    with monkeypatch.context() as fault:
        fault.setattr(attendance_target_store, "rollback_rows", lost_ack)
        with store.factory() as db, pytest.raises(EltError):
            store.service.rollback(db, run_id=store.run_id, owner_user_id=7)
    with store.factory() as db:
        run = db.get(EltRun, store.run_id)
        assert run.status == run.rollback_status == "outcome_unknown"
    before = store.attendance_db.read_bytes()
    result = snapshot(store, store.run_id)
    assert result["status"] == result["rollback_status"] == "completed"
    assert store.attendance_db.read_bytes() == before
    with _client(store, monkeypatch) as client:
        assert _names(client) == []


def test_formal_unowned_historical_roster_is_never_claimed_by_new_import(attendance_store):
    store = attendance_store
    with sqlite3.connect(store.attendance_db) as conn:
        conn.execute(
            "INSERT INTO attendance_employees (source_file,employee_name,department,main_department,attendance_group,employee_no,position,user_id) "
            "VALUES ('unknown-source','historical','','','','','','')"
        )
    before = store.attendance_db.read_bytes()
    with pytest.raises(EltError) as error:
        approve(store, snapshot(store, store.run_id)["preview_revision"])
    assert error.value.code == "ELT_ATTENDANCE_TARGET_OWNERSHIP_UNVERIFIED"
    assert store.attendance_db.read_bytes() == before


def test_mod_local_shadow_user_cannot_replace_host_account_authority(
    attendance_store, tmp_path, monkeypatch
):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    store = attendance_store
    engine = create_engine(
        f"sqlite:///{tmp_path / 'separate-host.db'}", connect_args={"check_same_thread": False}
    )
    User.__table__.create(engine)
    host_factory = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.HostSessionLocal", host_factory)
    try:
        with host_factory() as host_db:
            host_db.add(User(id=7, tenant_id=1, username="host-authority", password="unused"))
            host_db.commit()
        with store.factory() as db:
            previous = db.get(EltRun, store.run_id)
            upload_id = previous.upload_id
            assert db.get(User, 7).username == "isolated-7"
            store.run_id = store.service.create_preview(
                db, owner_user_id=7, upload_id=upload_id, target_type="attendance"
            )["id"]
        store.executor.futures[-1].result(timeout=10)
        assert _execute(store)["status"] == "completed"
        with store.factory() as db:
            binding = load_json(db.get(EltRun, store.run_id).receipt_json, {})["target_binding"]
            assert binding["owner_key"] == "host-authority"
        with _client(store, monkeypatch) as client:
            assert len(_names(client)) == 2
        with host_factory() as host_db:
            host_db.get(User, 7).is_active = False
            host_db.commit()
        with store.factory() as db, pytest.raises(EltError):
            store.service.create_preview(
                db, owner_user_id=7, upload_id=upload_id, target_type="attendance"
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("change", ["target_row", "approval", "owner", "missing_receipt"])
def test_unknown_batch_stays_unknown_when_original_proof_does_not_match(
    attendance_store, monkeypatch, change
):
    store = attendance_store
    _interrupt_after_target_commit(store, monkeypatch)
    if change in {"target_row", "missing_receipt"}:
        with sqlite3.connect(store.attendance_db) as conn:
            conn.execute(
                "UPDATE attendance_employees SET employee_name='changed' WHERE id=(SELECT MIN(id) FROM attendance_employees)"
                if change == "target_row"
                else "DELETE FROM attendance_elt_receipts"
            )
    else:
        with store.factory() as db:
            run = db.get(EltRun, store.run_id)
            if change == "approval":
                run.summary_json = "{}"
            else:
                draft = load_json(run.draft_json, {})
                draft["attendance_target"]["owner_user_id"] = 8
                run.draft_json = dump_json(draft)
            db.commit()
    before = hashlib.sha256(store.attendance_db.read_bytes()).hexdigest()
    assert snapshot(store, store.run_id)["status"] == "outcome_unknown"
    assert hashlib.sha256(store.attendance_db.read_bytes()).hexdigest() == before


def _elt_run_client(store, monkeypatch):
    from app.db.session import get_db_dependency
    from app.fastapi_routes import elt
    from app.infrastructure.auth import dependencies
    from app.infrastructure.tenant_scope import tenant_scope

    user = SimpleNamespace(id=7, tenant_id=1, username="owner", is_active=True)
    monkeypatch.setenv("FHD_ELT_CENTER_ENABLED", "1")
    monkeypatch.setattr(elt, "resolve_product_sku", lambda: "enterprise")
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda _request: user)
    monkeypatch.setattr(
        "app.application.facades.session_facade.get_auth_service",
        lambda: SimpleNamespace(has_permission=lambda _user, _code: True),
    )
    app = FastAPI()

    @app.middleware("http")
    async def request_tenant(request, call_next):
        with tenant_scope(1):
            return await call_next(request)

    def isolated_db():
        with store.factory() as db:
            yield db
            db.commit()

    app.dependency_overrides[get_db_dependency] = isolated_db
    app.include_router(elt.router)
    return TestClient(app, raise_server_exceptions=False)


def _rewrite_original_receipt(store, change):
    with sqlite3.connect(store.attendance_db) as conn:
        raw = conn.execute(
            "SELECT receipt_json FROM attendance_elt_receipts WHERE run_id=?", (store.run_id,)
        ).fetchone()[0]
        receipt = json.loads(raw)
        if change == "empty_rows":
            receipt["row_receipts"] = []
        elif change == "empty_entities":
            for proof in receipt["row_receipts"]:
                proof["entities"] = []
        elif change == "missing_employee":
            for proof in receipt["row_receipts"]:
                proof["entities"] = [
                    item for item in proof["entities"] if item["table"] != "attendance_employees"
                ]
        elif change == "hide_created":
            for proof in receipt["row_receipts"]:
                for item in proof["entities"]:
                    item["created"] = False
        elif change == "wrong_business_id":
            receipt["row_receipts"][0]["business_id"] = "another-approved-row"
        elif change == "oversized_id":
            for item in receipt["row_receipts"][0]["entities"]:
                if item["table"] == "attendance_employees":
                    item["id"] = 2**63
        else:
            raise AssertionError(change)
        conn.execute(
            "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?",
            (json.dumps(receipt, ensure_ascii=False, sort_keys=True), store.run_id),
        )
        conn.commit()


@pytest.mark.parametrize(
    "change",
    [
        "empty_rows",
        "empty_entities",
        "missing_employee",
        "hide_created",
        "wrong_business_id",
        "oversized_id",
    ],
)
def test_http_get_run_keeps_unknown_for_incomplete_row_proofs(
    attendance_store, monkeypatch, change
):
    store = attendance_store
    _interrupt_after_target_commit(store, monkeypatch)
    _rewrite_original_receipt(store, change)
    before = store.attendance_db.read_bytes()
    client = _elt_run_client(store, monkeypatch)
    try:
        response = client.get(f"/api/elt/runs/{store.run_id}")
    finally:
        client.close()
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "outcome_unknown"
    assert store.attendance_db.read_bytes() == before


def _interrupt_receipt_recovery(store, monkeypatch, rolling_back):
    from app.application.elt import attendance_target_store

    if rolling_back:
        assert _execute(store)["status"] == "completed"
        original = attendance_target_store.rollback_rows

        def lost_ack(*args, **kwargs):
            original(*args, **kwargs)
            raise EltError("ELT_TEST_ACK_LOST", "injected interruption after rollback commit")

        monkeypatch.setattr(attendance_target_store, "rollback_rows", lost_ack)
        with store.factory() as db, pytest.raises(EltError):
            store.service.rollback(db, run_id=store.run_id, owner_user_id=7)
        monkeypatch.setattr(attendance_target_store, "rollback_rows", original)
    else:
        _interrupt_after_target_commit(store, monkeypatch)


@pytest.mark.parametrize(
    ("rolling_back", "field", "value"),
    [
        (True, "batch_id", 2**63),
        (True, "batch_id", -(2**63) - 1),
        (True, "batch_id", True),
        (False, "source_name", "\ud800"),
        (False, "source_name", float("inf")),
        (False, "source_name", [[[[[["deep"]]]]]]),
    ],
)
def test_unknown_attendance_run_recovers_only_after_valid_receipt_is_restored(
    attendance_store, monkeypatch, rolling_back, field, value
):
    store = attendance_store
    _interrupt_receipt_recovery(store, monkeypatch, rolling_back)
    with sqlite3.connect(store.attendance_db) as conn:
        raw = conn.execute(
            "SELECT receipt_json FROM attendance_elt_receipts WHERE run_id=?", (store.run_id,)
        ).fetchone()[0]
        damaged = json.loads(raw)
        damaged[field] = value
        conn.execute(
            "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?",
            (json.dumps(damaged), store.run_id),
        )
    with store.factory() as db:
        token = db.get(EltRun, store.run_id).operation_token
    damaged_bytes = store.attendance_db.read_bytes()
    client = _elt_run_client(store, monkeypatch)
    try:
        response = client.get(f"/api/elt/runs/{store.run_id}")
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "outcome_unknown"
        with store.factory() as db:
            assert db.get(EltRun, store.run_id).operation_token == token
        assert store.attendance_db.read_bytes() == damaged_bytes
        with sqlite3.connect(store.attendance_db) as conn:
            conn.execute(
                "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?",
                (raw, store.run_id),
            )
        restored = store.attendance_db.read_bytes()
        recovered = client.get(f"/api/elt/runs/{store.run_id}")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["data"]["status"] == "completed"
        assert recovered.json()["data"]["rollback_status"] == (
            "completed" if rolling_back else None
        )
        assert store.attendance_db.read_bytes() == restored
    finally:
        client.close()


@pytest.mark.parametrize("rolling_back", [False, True], ids=["execute", "rollback"])
def test_http_get_run_maps_preflight_lock_and_deep_json_without_replay(
    attendance_store, monkeypatch, rolling_back
):
    from app.application.elt import attendance_target_store

    store = attendance_store
    _interrupt_receipt_recovery(store, monkeypatch, rolling_back)
    before = store.attendance_db.read_bytes()
    real_connect = sqlite3.connect
    target_uri = store.attendance_db.resolve().as_uri() + "?mode=ro"

    def no_wait_target_connect(database, *args, **kwargs):
        if database == target_uri:
            kwargs["timeout"] = 0
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(attendance_target_store.sqlite3, "connect", no_wait_target_connect)
    lock = real_connect(store.attendance_db, timeout=0)
    lock.execute("BEGIN EXCLUSIVE")
    client = _elt_run_client(store, monkeypatch)
    try:
        response = client.get(f"/api/elt/runs/{store.run_id}")
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "outcome_unknown"
        lock.rollback()

        with sqlite3.connect(store.attendance_db) as conn:
            raw = conn.execute(
                "SELECT receipt_json FROM attendance_elt_receipts WHERE run_id=?", (store.run_id,)
            ).fetchone()[0]
            deep = '{"nested":' + "[" * 10000 + "0" + "]" * 10000 + "}"
            conn.execute(
                "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?",
                (deep, store.run_id),
            )
            conn.commit()
        corrupted = store.attendance_db.read_bytes()
        response = client.get(f"/api/elt/runs/{store.run_id}")
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "outcome_unknown"
        assert store.attendance_db.read_bytes() == corrupted
    finally:
        client.close()
        lock.close()

    with sqlite3.connect(store.attendance_db) as conn:
        conn.execute(
            "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?", (raw, store.run_id)
        )
        conn.commit()
    recovered = snapshot(store, store.run_id)
    assert recovered["status"] == "completed"
    if rolling_back:
        assert recovered["rollback_status"] == "completed"
    else:
        assert recovered["rollback_status"] is None
    assert store.attendance_db.read_bytes() != corrupted
    assert before != corrupted


def test_http_get_run_maps_second_read_lock_then_recovers_without_replay(
    attendance_store, monkeypatch
):
    from app.application.elt import service_history

    store = attendance_store
    _interrupt_after_target_commit(store, monkeypatch)
    before = store.attendance_db.read_bytes()
    original_finish = service_history.finish_output
    lock = sqlite3.connect(store.attendance_db, timeout=0, check_same_thread=False)

    def locked_finish(receipt, rows, context):
        lock.execute("BEGIN EXCLUSIVE")
        try:
            return original_finish(receipt, rows, context)
        finally:
            lock.rollback()

    monkeypatch.setattr(service_history, "finish_output", locked_finish)
    client = _elt_run_client(store, monkeypatch)
    try:
        response = client.get(f"/api/elt/runs/{store.run_id}")
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "outcome_unknown"
        assert store.attendance_db.read_bytes() == before

        monkeypatch.setattr(service_history, "finish_output", original_finish)
        recovered = client.get(f"/api/elt/runs/{store.run_id}")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["data"]["status"] == "completed"
        assert store.attendance_db.read_bytes() == before
    finally:
        client.close()
        lock.close()


@pytest.mark.parametrize("field", ["run_id", "request_sha256"])
def test_preview_never_skips_rows_with_mismatched_receipt_identity(attendance_store, field):
    from app.application.elt.targets.batch import AttendanceAdapter

    store = attendance_store
    assert _execute(store)["status"] == "completed"
    with sqlite3.connect(store.attendance_db) as conn:
        raw = conn.execute(
            "SELECT receipt_json FROM attendance_elt_receipts WHERE run_id=?", (store.run_id,)
        ).fetchone()[0]
    receipt = json.loads(raw)
    row = {
        "employee_name": "SYNTHETIC-KEEP",
        "business_id": receipt["row_receipts"][0]["business_id"],
    }

    def preview():
        context = {
            "attendance_target": store.attendance_target,
            "upload_path": str(store.workbook),
            "file_sha256": receipt["file_sha256"],
            "run_id": "new-preview",
        }
        return AttendanceAdapter().preview(None, row, allowed_update_fields=[], context=context)

    assert preview().action == "skip"
    with sqlite3.connect(store.attendance_db) as conn:
        conn.execute(
            "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?",
            (json.dumps({**receipt, field: "different"}), store.run_id),
        )
    before = store.attendance_db.read_bytes()
    decision = preview()
    assert decision.action == "error" and decision.reason == "attendance_replay_unverified"
    assert store.attendance_db.read_bytes() == before
    with sqlite3.connect(store.attendance_db) as conn:
        conn.execute(
            "UPDATE attendance_elt_receipts SET receipt_json=? WHERE run_id=?", (raw, store.run_id)
        )
    assert preview().action == "skip"
