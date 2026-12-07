"""The market reads the original host HTTP endpoint and persists the same totals."""

import json
import os
import socket
import time
import uuid
from contextlib import closing
from pathlib import Path
from threading import Thread

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.fastapi_routes.payment_reconcile_internal_api import router as host_router

START = "2026-12-01T00:00:00Z"
END = "2026-12-02T00:00:00Z"
WHEN = "2026-12-01T08:00:00Z"
OLD = "2026-11-29T00:00:00Z"
BODY = {"period_start": START, "period_end": END}
PREVIEW = "/api/internal/reconciliation/preview"
CYCLE = "/api/internal/reconciliation/run-cycle"
KEY = {"X-Internal-Api-Key": "isolated-contract-test"}


def host_order(number, cents, *, created=WHEN, paid=WHEN, **changes):
    return {
        "out_trade_no": number,
        "trade_no": f"trade-{number}",
        "amount_cents": cents,
        "created_at": created,
        "paid_at": paid,
        "status": "paid",
        **changes,
    }


def market_order(number, amount, **changes):
    return {
        "out_trade_no": number,
        "trade_no": f"trade-{number}",
        "total_amount": amount,
        "created_at": WHEN,
        "paid_at": WHEN,
        "status": "paid",
        **changes,
    }


@pytest.fixture
def case(tmp_path, monkeypatch):
    market_root = Path(__file__).resolve().parents[3] / "成都修茈科技有限公司/MODstore_deploy"
    monkeypatch.syspath_prepend(str(market_root))
    from modstore_server import auth_service, reconciliation
    from modstore_server.models import (
        AuthorEarning,
        ReconciliationReport,
        RefundRequest,
        Transaction,
        User,
    )

    url = os.getenv("XCAGI_TEST_POSTGRES_URL")
    if url:
        assert make_url(url).database.endswith("_test")
        root = create_engine(url)
        schema = "reconciliation_" + uuid.uuid4().hex
        with root.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'market.sqlite'}")

    tables = set()

    def add(table):
        if table not in tables:
            tables.add(table)
            for fk in table.foreign_keys:
                add(fk.column.table)

    for model in (ReconciliationReport, Transaction, AuthorEarning, RefundRequest):
        add(model.__table__)
    ReconciliationReport.metadata.create_all(engine, tables=list(tables))
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        db.add_all(
            [
                User(id=301, username="report-admin", password_hash="synthetic", is_admin=True),
                User(id=302, username="report-member", password_hash="synthetic", is_admin=False),
            ]
        )
    monkeypatch.setattr(reconciliation, "get_session_factory", lambda: sessions)
    monkeypatch.setattr(auth_service, "get_session_factory", lambda: sessions)
    monkeypatch.setenv("MODSTORE_JWT_SECRET", "isolated-reconciliation-acceptance-secret")
    monkeypatch.setenv("XCAGI_MARKET_INTERNAL_API_KEY", KEY["X-Internal-Api-Key"])
    monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "json")
    monkeypatch.setenv("PAYMENT_BACKEND", "python")
    # All provider HTTP in this fixture targets its loopback server.
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    ledger = tmp_path / "host.json"
    directory = tmp_path / "market-orders"
    directory.mkdir()
    monkeypatch.setenv("MODEL_PAYMENT_ORDER_STORE_PATH", str(ledger))
    monkeypatch.setenv("MODSTORE_PAYMENT_ORDERS_DIR", str(directory))
    ledger.write_text('{"orders":{}}')
    host = FastAPI()
    host.include_router(host_router)
    market = FastAPI()
    market.include_router(reconciliation.router)

    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        monkeypatch.setenv("XCAGI_FHD_INTERNAL_URL", f"http://127.0.0.1:{port}")
        server = uvicorn.Server(uvicorn.Config(host, lifespan="off", ws="none", log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            with TestClient(market) as client:
                yield client, ledger, directory, engine, ReconciliationReport
        finally:
            server.should_exit = True
            thread.join(10)
            engine.dispose()
            if url:
                with root.begin() as db:
                    db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
                root.dispose()


def write_rows(ledger, directory, host, market):
    ledger.write_text(json.dumps({"orders": {row["out_trade_no"]: row for row in host}}))
    for row in market:
        (directory / f"order_{row['out_trade_no']}.json").write_text(json.dumps(row))


@pytest.mark.parametrize(
    ("host", "market", "orders", "gmv"),
    [
        ([], [market_order("M", "10.00")], 1, 10.0),
        ([host_order("H", 1234)], [], 1, 12.34),
        ([host_order("H", 1234)], [market_order("M", "10.00")], 2, 22.34),
        ([host_order("H", 1234)], [market_order("H", "12.34")], 1, 12.34),
    ],
)
def test_real_host_http_supplies_exact_market_and_stored_totals(case, host, market, orders, gmv):
    client, ledger, directory, engine, Report = case
    write_rows(ledger, directory, host, market)
    assert client.post(PREVIEW, json=BODY).status_code == 403
    result = client.post(PREVIEW, json=BODY, headers=KEY)
    assert result.status_code == 200, result.text
    snap = result.json()["payment_reconcile"]["platform_snapshot"]
    assert (snap["total_orders"], snap["total_gmv"]) == (orders, gmv)
    assert snap["fhd_host_orders"]["included"]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(Report)) == 0
    run = client.post(
        CYCLE, json={**BODY, "auto_confirm": True, "alipay_statement_total_cny": gmv}, headers=KEY
    )
    assert run.status_code == 200 and run.json()["auto_confirmed"], run.text
    assert run.json()["report"]["status"] == "confirmed"
    assert run.json()["report"]["confirmed_at"] is not None
    engine.dispose()
    with engine.connect() as conn:
        stored = conn.execute(select(Report.total_orders, Report.total_gmv, Report.status)).one()
        assert (stored.total_orders, float(stored.total_gmv), stored.status) == (
            orders,
            gmv,
            "confirmed",
        )

    from modstore_server.auth_service import create_access_token

    path = f"/api/admin/reconciliation/{run.json()['report_id']}"
    assert client.get(path).status_code == 401
    for uid, name, role, status in [
        (302, "report-member", False, 403),
        (301, "report-admin", True, 200),
    ]:
        token = create_access_token(uid, name, is_admin=role)
        read = client.get(path, headers={"Authorization": f"Bearer {token}"})
        assert read.status_code == status, read.text
        if role:
            assert read.json()["report"]["total_gmv"] == gmv
            assert read.json()["report"]["total_orders"] == orders


def test_late_payment_partial_refund_and_half_open_utc_reconciled_independently(case):
    client, ledger, directory, engine, Report = case
    refunded = host_order(
        "refunded",
        1200,
        created=OLD,
        paid=OLD,
        status="partially_refunded",
        refund_attempts={
            "r1": {
                "out_request_no": "r1",
                "state": "confirmed",
                "confirmed_at": WHEN,
                "amount_cents": 325,
            },
            "r2": {
                "out_request_no": "r2",
                "state": "pending_provider_confirmation",
                "amount_cents": 25,
            },
        },
    )
    write_rows(
        ledger,
        directory,
        [
            refunded,
            host_order("late", 1234, created=OLD, paid="2026-11-30T20:00:00-05:00"),
            host_order("edge", 999, paid=END),
            {
                "out_trade_no": "pending",
                "status": "pending_payment",
                "amount_cents": 5678,
                "created_at": OLD,
            },
        ],
        [market_order("M", ".01"), market_order("N", ".02")],
    )
    run = client.post(CYCLE, json=BODY, headers=KEY)
    assert run.status_code == 200, run.text
    with engine.connect() as db:
        record = db.execute(
            select(
                Report.total_orders, Report.total_gmv, Report.refunds_count, Report.refunds_amount
            )
        ).one()
        assert (
            record.total_orders,
            str(record.total_gmv),
            record.refunds_count,
            str(record.refunds_amount),
        ) == (3, "12.37", 1, "3.25")


@pytest.mark.parametrize(
    "fault",
    [
        "unconfigured",
        "missing_host",
        "missing_orders",
        "unreadable",
        "missing_evidence",
        "unconfirmed_host_refund",
        "incomplete_refund_amount",
        "market_refund_flag_only",
        "report_overflow",
        "older_contract",
        "host_unreachable",
        "unknown_authority",
        "unknown_market_authority",
        "conflict",
        "cross_order_trade",
        "corrupt_market",
        "missing_market",
    ],
)
def test_incomplete_sources_never_create_or_confirm_a_report(case, monkeypatch, fault):
    client, ledger, directory, engine, Report = case
    write_rows(ledger, directory, [host_order("H", 1234)], [])
    if fault == "unconfigured":
        monkeypatch.delenv("XCAGI_FHD_INTERNAL_URL")
    elif fault == "missing_host":
        ledger.unlink()
    elif fault == "missing_orders":
        ledger.write_text("{}")
    elif fault == "unreadable":
        ledger.write_text("{")
    elif fault == "missing_evidence":
        write_rows(ledger, directory, [host_order("H", 1234, trade_no=None)], [])
    elif fault == "unconfirmed_host_refund":
        write_rows(ledger, directory, [host_order("H", 1234, status="refunded")], [])
    elif fault == "incomplete_refund_amount":
        write_rows(
            ledger,
            directory,
            [
                host_order(
                    "H",
                    1234,
                    status="refunded",
                    refund_attempts={
                        "r1": {
                            "state": "confirmed",
                            "out_request_no": "r1",
                            "confirmed_at": WHEN,
                            "amount_cents": 12,
                        }
                    },
                )
            ],
            [],
        )
    elif fault == "market_refund_flag_only":
        write_rows(
            ledger, directory, [], [market_order("M", "10.00", refunded=True, updated_at=WHEN)]
        )
    elif fault == "report_overflow":
        write_rows(ledger, directory, [host_order("H", 1_000_000_000_000)], [])
    elif fault == "older_contract":
        import httpx

        monkeypatch.setattr(
            httpx,
            "get",
            lambda *_a, **_k: httpx.Response(
                200,
                request=httpx.Request("GET", "http://host.test"),
                json={
                    "success": True,
                    "fhd_host_snapshot": {
                        "orders": [],
                        "totals": {},
                        "period_start": START,
                        "period_end": END,
                    },
                },
            ),
        )
    elif fault == "host_unreachable":
        monkeypatch.setenv("XCAGI_FHD_INTERNAL_URL", "http://127.0.0.1:1")
    elif fault == "unknown_authority":
        monkeypatch.setenv("MODEL_PAYMENT_BACKEND", "postgres")
    elif fault == "unknown_market_authority":
        monkeypatch.setenv("PAYMENT_BACKEND", "java")
    elif fault == "conflict":
        write_rows(ledger, directory, [host_order("H", 1234)], [market_order("H", "10.00")])
    elif fault == "cross_order_trade":
        write_rows(
            ledger,
            directory,
            [host_order("H", 1234)],
            [market_order("M", "12.34", trade_no="trade-H")],
        )
    elif fault == "corrupt_market":
        (directory / "order_bad.json").write_text("{")
    else:
        directory.rmdir()
    for endpoint in (PREVIEW, CYCLE):
        response = client.post(endpoint, json={**BODY, "auto_confirm": True}, headers=KEY)
        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "payment_reconciliation_incomplete"
    with engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(Report)) == 0


def test_market_confirmed_refund_row_and_its_json_flag_count_once(case):
    from datetime import datetime

    from modstore_server.models import RefundRequest
    from sqlalchemy.orm import Session

    client, ledger, directory, engine, _ = case
    write_rows(ledger, directory, [], [market_order("M", "10.00", refunded=True)])
    with Session(engine) as db, db.begin():
        db.add_all(
            [
                RefundRequest(
                    user_id=302,
                    order_no="M",
                    amount="1.11",
                    reason="test",
                    status="refunded",
                    updated_at=datetime(2026, 12, 1, 9),
                ),
                RefundRequest(
                    user_id=302,
                    order_no="M",
                    amount="2.00",
                    reason="test",
                    status="pending",
                    updated_at=datetime(2026, 12, 1, 10),
                ),
            ]
        )
    result = client.post(PREVIEW, json=BODY, headers=KEY)
    assert result.status_code == 200, result.text
    snap = result.json()["payment_reconcile"]["platform_snapshot"]
    assert (
        snap["total_orders"],
        snap["total_gmv"],
        snap["refunds_count"],
        snap["refunds_amount"],
    ) == (1, 10.0, 1, 1.11)


@pytest.mark.parametrize(
    ("market_refund", "expected_count", "expected_amount"), [("r1", 1, 1.25), ("r2", 2, 2.50)]
)
def test_refunds_on_same_order_match_only_original_refund_request(
    case, market_refund, expected_count, expected_amount
):
    client, ledger, directory, _, _ = case
    refunded = host_order(
        "H",
        1234,
        status="partially_refunded",
        refund_attempts={
            "r1": {
                "out_request_no": "r1",
                "state": "confirmed",
                "confirmed_at": WHEN,
                "amount_cents": 125,
            }
        },
    )
    mirror = market_order(
        "H",
        "12.34",
        refunded=True,
        refunded_at=WHEN,
        refund_amount="1.25",
        out_request_no=market_refund,
    )
    write_rows(ledger, directory, [refunded], [mirror])
    res = client.post(PREVIEW, json=BODY, headers=KEY)
    assert res.status_code == 200, res.text
    snap = res.json()["payment_reconcile"]["platform_snapshot"]
    assert (snap["total_orders"], snap["refunds_count"], snap["refunds_amount"]) == (
        1,
        expected_count,
        expected_amount,
    )


def _account_refund(number, *, credit_source="cash", **changes):
    import hashlib
    from datetime import datetime

    from modstore_server.models import Transaction

    fields = {
        "user_id": 302,
        "txn_type": "refund",
        "status": "completed",
        "idempotency_key": "refund:302:" + hashlib.sha256(number.encode()).hexdigest(),
        "allocation_json": json.dumps({"source_order_id": number, "refund_amount": "3.25"}),
        "amount": "0.00" if credit_source == "membership" else "-3.25",
        "credit_source": credit_source,
        "created_at": datetime.fromisoformat(START).replace(tzinfo=None),
    }
    return Transaction(**{**fields, **changes})


@pytest.mark.parametrize("projected", [False, True])
@pytest.mark.parametrize("credit_source", ["cash", "membership"])
def test_native_account_refund_uses_committed_receipt_before_or_after_projection(
    case, projected, credit_source
):
    from sqlalchemy.orm import Session

    client, ledger, directory, engine, Report = case
    order = market_order("account-order", "3.25", created_at=OLD, paid_at=OLD, user_id=302)
    if credit_source == "membership":
        order.update(order_kind="plan", membership_contract={"version": 1})
    if projected:
        order.update(refunded=True, updated_at=END)
    write_rows(ledger, directory, [], [order])
    number = order["out_trade_no"]
    with Session(engine) as db, db.begin():
        db.add(_account_refund(number, credit_source=credit_source))
    for path in (PREVIEW, CYCLE):
        result = client.post(path, json=BODY, headers=KEY)
        assert result.status_code == 200, result.text
        if path == PREVIEW:
            snap = result.json()["payment_reconcile"]["platform_snapshot"]
            assert (snap["total_gmv"], snap["refunds_count"], snap["refunds_amount"]) == (
                0,
                1,
                3.25,
            )
    with engine.connect() as db:
        row = db.execute(
            select(Report.total_gmv, Report.refunds_count, Report.refunds_amount)
        ).one()
        assert (str(row.total_gmv), row.refunds_count, str(row.refunds_amount)) == (
            "0.00",
            1,
            "3.25",
        )


@pytest.mark.parametrize("edited_at", [OLD, WHEN])
def test_order_edit_time_cannot_date_a_legacy_refund(case, edited_at):
    client, ledger, directory, engine, Report = case
    order = market_order(
        "legacy",
        "10.00",
        refunded=True,
        out_request_no="r1",
        refund_amount="1.25",
        updated_at=edited_at,
    )
    write_rows(ledger, directory, [], [order])
    for path in (PREVIEW, CYCLE):
        result = client.post(path, json={**BODY, "auto_confirm": True}, headers=KEY)
        assert result.status_code == 503, result.text
        assert result.json()["detail"]["code"] == "payment_reconciliation_incomplete"
    with engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(Report)) == 0


@pytest.mark.parametrize("fault", ["orphan", "key", "amount", "owner", "duplicate", "request"])
def test_conflicting_account_refund_receipts_never_create_a_report(case, fault):
    from modstore_server.models import RefundRequest
    from sqlalchemy.orm import Session

    client, ledger, directory, engine, Report = case
    number = "account-order"
    order = market_order(number, "3.25", user_id=301 if fault == "owner" else 302)
    write_rows(ledger, directory, [], [] if fault == "orphan" else [order])
    receipt = _account_refund(number)
    if fault == "key":
        receipt.idempotency_key = "refund:302:wrong-order"
    if fault == "amount":
        receipt.amount = "-3.24"
    with Session(engine) as db, db.begin():
        db.add(receipt)
        if fault == "duplicate":
            db.add(_account_refund(number))
        if fault == "request":
            db.add(
                RefundRequest(
                    user_id=302, order_no=number, amount="3.25", reason="test", status="refunded"
                )
            )
    result = client.post(CYCLE, json={**BODY, "auto_confirm": True}, headers=KEY)
    assert result.status_code == 503, result.text
    assert result.json()["detail"]["code"] == "payment_reconciliation_incomplete"
    with engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(Report)) == 0
