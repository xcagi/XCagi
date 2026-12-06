"""Read the mounted ledger summary with real authenticated tenant context and storage."""

import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.fastapi_routes.finance_unified_ledger import router
from app.middleware.industry_context import IndustryContextMiddleware
from tests.fixtures.finance_ledger import ledger_storage, transactions

SUMMARY = "/api/finance/unified-ledger/summary"


def client_for(market_user_id=None):
    app = FastAPI()
    app.add_middleware(IndustryContextMiddleware)
    app.include_router(router)
    client = TestClient(app)
    if market_user_id is not None:
        client.cookies.set("session_id", f"finance-fixture-{market_user_id}")
    return client


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
def test_original_http_summarizes_the_entire_owned_ledger(tmp_path, monkeypatch, postgres):
    with (
        ledger_storage(tmp_path, monkeypatch, postgres=postgres, tenant_id=None) as engine,
        client_for(10) as client,
    ):
        transactions(engine, [("manual", 1000, 1, 10)] * 1999)
        for count in (1999, 2000, 2001):
            if count > 1999:
                transactions(engine, [("manual", 1000, 1, 10)])
            response = client.get(SUMMARY)
            assert response.status_code == 200, response.text
            assert response.json()["summary"] == {
                "manual": {"count": count, "amount_cents": count * 1000}
            }
            with engine.connect() as conn:
                actual = conn.execute(
                    text(
                        "SELECT count(*), sum(amount) FROM financial_transactions WHERE tenant_id=1"
                    )
                ).one()
            assert (actual[0], int(actual[1] * 100)) == (count, count * 1000)

        transactions(
            engine,
            [
                ("contract", -151, 1, 10),
                ("contract", 29, 1, 11),
                ("token", 1, 1, 10),
                ("", 3, 1, 11),
                ("manual", 9012, 2, 12),
            ],
        )
        assert client.get(SUMMARY).json()["summary"] == {
            "manual": {"count": 2002, "amount_cents": 2001003},
            "contract": {"count": 2, "amount_cents": -122},
            "token": {"count": 1, "amount_cents": 1},
        }
        assert client.get(SUMMARY, params={"market_user_id": 11}).json()["summary"] == {
            "contract": {"count": 1, "amount_cents": 29},
            "manual": {"count": 1, "amount_cents": 3},
        }
        with client_for(12) as other:
            assert other.get(SUMMARY).json()["summary"] == {
                "manual": {"count": 1, "amount_cents": 9012}
            }
        assert client.get(SUMMARY, params={"market_user_id": 12}).json()["summary"] == {}
        assert client.get(SUMMARY, params={"market_user_id": 0}).status_code == 422
        with client_for() as anonymous:
            response = anonymous.get(SUMMARY)
            assert (response.status_code, response.json()["summary"]) == (403, None)


def insert_invoices(tmp_path, rows):
    from app.domain.shared_services.user_cs_crm_store import ensure_crm_schema

    ensure_crm_schema()
    with sqlite3.connect(tmp_path / "crm.db") as conn:
        conn.executemany(
            "INSERT INTO cs_crm_invoices(market_user_id,invoice_no,amount_cents,issued_at,created_at) VALUES(?,'synthetic',?,'2026-01-01','2026-01-01')",
            rows,
        )


def test_owned_legacy_sources_are_complete_and_follow_original_precedence(tmp_path, monkeypatch):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None) as engine, client_for(10) as client:
        pipeline = tmp_path / "pipeline"
        (pipeline / "10.json").write_text(
            json.dumps(
                {
                    "market_user_id": 10,
                    "invoice": {"amount_cents": 35},
                    "payment": {"confirmed_at": "date", "amount_cents": -9},
                }
            )
        )
        (pipeline / "11.json").write_text(
            json.dumps({"market_user_id": 11, "invoice": {"amount_cents": 2}})
        )
        # Unowned historic files are never required to answer the authenticated query.
        (pipeline / "12.json").write_text("unavailable in this snapshot")
        (pipeline / "13.json").write_text("inactive user")
        assert client.get(SUMMARY).json()["summary"] == {
            "contract": {"count": 3, "amount_cents": 28}
        }
        assert client.get(SUMMARY, params={"market_user_id": 11}).json()["summary"] == {
            "contract": {"count": 1, "amount_cents": 2}
        }
        insert_invoices(tmp_path, [(10, 7)] * 2001 + [(11, -3), (12, 19700), (13, 11100)])
        assert client.get(SUMMARY).json()["summary"] == {
            "contract": {"count": 2002, "amount_cents": 14004}
        }
        assert client.get(SUMMARY, params={"market_user_id": 10}).json()["summary"] == {
            "contract": {"count": 2001, "amount_cents": 14007}
        }
        for outside in (12, 13):
            assert client.get(SUMMARY, params={"market_user_id": outside}).json()["summary"] == {}

        transactions(engine, [("token", -150, 1, 10)])
        assert client.get(SUMMARY).json()["summary"] == {
            "token": {"count": 1, "amount_cents": -150}
        }
        assert client.get(SUMMARY, params={"market_user_id": 11}).json()["summary"] == {
            "contract": {"count": 1, "amount_cents": -3}
        }


@pytest.mark.parametrize(
    "failure",
    [
        "db",
        "crm",
        "crm_amount",
        "pipeline_json",
        "pipeline_owner",
        "nested_owner",
        "invalid_invoice",
        "invalid_payment",
        "missing_invoice_amount",
        "missing_confirmed_payment_amount",
        "amount_without_unit",
        "primary_amount",
        "fractional_cents",
        "unreadable_root",
    ],
)
def test_storage_errors_return_no_financial_total(tmp_path, monkeypatch, failure):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None) as engine, client_for(10) as client:
        pipeline = tmp_path / "pipeline"
        if failure == "db":
            with engine.begin() as conn:
                conn.exec_driver_sql("DROP TABLE financial_transactions")
            insert_invoices(tmp_path, [(10, 99)])
        elif failure == "primary_amount":
            transactions(engine, [("manual", 100, 1, 10)])
            with engine.begin() as conn:
                conn.exec_driver_sql(
                    "UPDATE financial_transactions SET amount='unknown' WHERE tenant_id=1"
                )
        elif failure == "crm":
            (tmp_path / "crm.db").write_bytes(b"not a sqlite database")
        elif failure == "crm_amount":
            insert_invoices(tmp_path, [(10, "missing")])
        elif failure == "unreadable_root":
            pipeline.rmdir()
            pipeline.write_text("not a directory")
        else:
            corrupt = {
                "pipeline_json": "{",
                "pipeline_owner": '{"market_user_id":11}',
                "nested_owner": '{"market_user_id":10,"invoice":{"market_user_id":12,"amount_cents":700}}',
                "invalid_invoice": '{"market_user_id":10,"invoice":"unreadable"}',
                "invalid_payment": '{"market_user_id":10,"payment":["unreadable"]}',
                "missing_invoice_amount": '{"market_user_id":10,"invoice":{"invoice_no":"test"}}',
                "missing_confirmed_payment_amount": '{"market_user_id":10,"payment":{"confirmed_at":"confirmed"}}',
                "amount_without_unit": '{"market_user_id":10,"invoice":{"amount":700}}',
                "fractional_cents": '{"market_user_id":10,"invoice":{"amount_cents":3.75}}',
            }
            (pipeline / "10.json").write_text(corrupt[failure])
        response = client.get(SUMMARY)
        assert response.status_code == 500, response.text
        assert response.json()["summary"] is None and response.json()["success"] is False


def test_postgres_primary_storage_failure_does_not_fall_back(tmp_path, monkeypatch):
    with (
        ledger_storage(tmp_path, monkeypatch, postgres=True, tenant_id=None) as engine,
        client_for(10) as client,
    ):
        insert_invoices(tmp_path, [(10, 99)])
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE financial_transactions")
        response = client.get(SUMMARY)
        assert response.status_code == 500
        assert response.json()["summary"] is None and response.json()["success"] is False


def test_explicit_zero_cents_are_valid_for_both_legacy_documents(tmp_path, monkeypatch):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None), client_for(10) as client:
        (tmp_path / "pipeline" / "10.json").write_text(
            '{"market_user_id":10,"invoice":{"amount_cents":0,"amount":75},'
            '"payment":{"confirmed_at":"confirmed","contract_amount_cents":0,"amount_cents":400}}'
        )
        assert client.get(SUMMARY).json()["summary"] == {
            "contract": {"count": 2, "amount_cents": 0}
        }
