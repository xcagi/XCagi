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


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
@pytest.mark.parametrize(
    ("invoice_cents", "payment_cents", "expected"),
    [(0, 0, [0, 0]), (-5, "-7", [-5, -7]), ("5", None, [5, 400])],
)
def test_legacy_list_and_summary_read_the_same_declared_cents(
    tmp_path, monkeypatch, postgres, invoice_cents, payment_cents, expected
):
    with (
        ledger_storage(tmp_path, monkeypatch, postgres=postgres, tenant_id=None),
        client_for(10) as client,
    ):
        voucher = {
            "market_user_id": 10,
            "invoice": {"amount_cents": invoice_cents, "amount": 75},
            "payment": {
                "confirmed_at": "confirmed",
                "contract_amount_cents": payment_cents,
                "amount_cents": 400,
            },
        }
        source = tmp_path / "pipeline" / "10.json"
        source.write_text(json.dumps(voucher))
        params = {"market_user_id": 10}
        response = client.get("/api/finance/unified-ledger", params=params)
        assert response.status_code == 200, response.text
        rows = response.json()["items"]
        assert [row["source_type"] for row in rows] == ["crm_invoice", "pipeline_payment"]
        assert [row["amount_cents"] for row in rows] == expected
        assert rows[0]["document_only"] and not rows[0]["settlement_verified"]
        summary = client.get(SUMMARY, params=params)
        assert summary.status_code == 200, summary.text
        assert summary.json()["summary"] == {
            "contract": {"count": 2, "amount_cents": sum(expected)}
        }
        assert json.loads(source.read_text()) == voucher


@pytest.mark.parametrize("bad", [True, 3.75, "invalid", ""])
@pytest.mark.parametrize("kind", ["invoice", "payment"])
def test_invalid_declared_cents_do_not_display_a_legacy_substitute(
    tmp_path, monkeypatch, bad, kind
):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None), client_for(10) as client:
        record = (
            {"amount_cents": bad, "amount": 75}
            if kind == "invoice"
            else {"confirmed_at": "confirmed", "contract_amount_cents": bad, "amount_cents": 400}
        )
        (tmp_path / "pipeline" / "10.json").write_text(
            json.dumps({"market_user_id": 10, kind: record})
        )
        params = {"market_user_id": 10}
        listing = client.get("/api/finance/unified-ledger", params=params)
        assert listing.status_code == 500 and listing.json()["items"] == []
        total = client.get(SUMMARY, params=params)
        assert total.status_code == 500 and total.json()["summary"] is None


def test_legacy_display_amount_is_not_a_confirmed_total(tmp_path, monkeypatch):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None), client_for(10) as client:
        source = tmp_path / "pipeline" / "10.json"
        params = {"market_user_id": 10}
        for invoice, expected in [({"amount": 75.0}, 75), ({"invoice_no": "synthetic"}, 0)]:
            source.write_text(json.dumps({"market_user_id": 10, "invoice": invoice}))
            listing = client.get("/api/finance/unified-ledger", params=params)
            assert listing.status_code == 200, listing.text
            (row,) = listing.json()["items"]
            assert row["amount_cents"] == expected and row["settlement_verified"] is False
            total = client.get(SUMMARY, params=params)
            assert total.status_code == 500 and total.json()["summary"] is None

        source.write_text(json.dumps({"market_user_id": 10, "payment": {"confirmed_at": "date"}}))
        listing = client.get("/api/finance/unified-ledger", params=params)
        assert listing.status_code == 500 and listing.json()["items"] == []


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
def test_list_uses_the_owned_ledger_sources(tmp_path, monkeypatch, postgres):
    from app.domain.shared_services import user_cs_pipeline

    path = "/api/finance/unified-ledger"
    with (
        ledger_storage(tmp_path, monkeypatch, postgres=postgres, tenant_id=None) as engine,
        client_for(10) as first,
        client_for(12) as second,
        client_for(13) as inactive,
        client_for() as anonymous,
    ):
        for denied in (anonymous, inactive):
            for url in (path, SUMMARY):
                reply = denied.get(url)
                assert reply.status_code == 403 and reply.json()["success"] is False
        root = tmp_path / "pipeline"
        for account in (10, 11, 12, 13):
            (root / f"{account}.json").write_text(
                json.dumps(
                    {
                        "market_user_id": account,
                        "invoice": {"amount_cents": account},
                        "payment": {"confirmed_at": "confirmed", "contract_amount_cents": 0},
                    }
                )
            )
        opened = []
        original = user_cs_pipeline._read_pipeline_file

        def observed(filename, *, strict=False):
            opened.append((int(filename.stem), strict))
            return original(filename, strict=strict)

        monkeypatch.setattr(user_cs_pipeline, "_read_pipeline_file", observed)

        def rows(client, **filters):
            reply = client.get(path, params=filters)
            assert reply.status_code == 200, reply.text
            result = reply.json()
            assert result["success"] and result["count"] == len(result["items"])
            return [(r["market_user_id"], r["amount_cents"]) for r in result["items"]]

        assert rows(first) == [(10, 10), (10, 0), (11, 11), (11, 0)]
        assert opened == [(10, True), (11, True)]
        opened.clear()
        assert rows(first, market_user_id=12) == rows(first, market_user_id=13) == []
        assert opened == []
        assert rows(second) == [(12, 12), (12, 0)]
        assert rows(first, market_user_id=11, limit=1) == [(11, 11)]
        assert rows(first, track="token") == []
        insert_invoices(tmp_path, [(10, -19), (11, 0), (12, 300), (13, 500), (10, 41)])
        assert rows(first, limit=2) == [(10, 41), (11, 0)]
        assert rows(first, market_user_id=11) == [(11, 0)]
        assert rows(second) == [(12, 300)]
        assert rows(first, market_user_id=12) == []
        from app.db.models.user import User

        with engine.begin() as conn:
            conn.execute(
                User.__table__.update().where(User.market_user_id == 11).values(is_active=False)
            )
        assert rows(first) == [(10, 41), (10, -19)]
        assert rows(first, market_user_id=11) == []
        transactions(
            engine, [("manual", 7, 1, 10), ("token", 17, 2, 12), ("manual", 400, None, 10)]
        )
        assert rows(first) == [(10, 7)]
        assert rows(second) == [(12, 17)]
        assert rows(first, track="contract", limit=1) == [(10, 41)]
        from app.db.models.user import Session as UserSession

        with engine.begin() as conn:
            conn.execute(
                UserSession.__table__.delete().where(UserSession.session_id == "finance-fixture-10")
            )
        assert first.get(path).status_code == first.get(SUMMARY).status_code == 403


@pytest.mark.parametrize("failure", ["archive", "crm", "file", "invoice", "payment"])
def test_list_withholds_incomplete_or_unowned_records(tmp_path, monkeypatch, failure):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None) as engine, client_for(10) as client:
        if failure == "archive":
            insert_invoices(tmp_path, [(10, 77)])
            with engine.begin() as conn:
                conn.exec_driver_sql("DROP TABLE financial_transactions")
        elif failure == "crm":
            (tmp_path / "crm.db").write_bytes(b"invalid synthetic database")
        else:
            body = {
                "market_user_id": 10,
                "invoice": {"amount_cents": 19},
                "payment": {"confirmed_at": "confirmed", "amount_cents": 0},
            }
            if failure == "file":
                body["market_user_id"] = 12
            else:
                body[failure]["market_user_id"] = 12
            (tmp_path / "pipeline" / "10.json").write_text(json.dumps(body))
        reply = client.get("/api/finance/unified-ledger")
        assert reply.status_code == 500 and reply.json()["items"] == []
        assert reply.json()["success"] is False


@pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
def test_ledger_preserves_original_currencies(tmp_path, monkeypatch, postgres):
    from sqlalchemy import insert

    from app.db.models.finance import FinancialTransaction

    with (
        ledger_storage(tmp_path, monkeypatch, postgres=postgres, tenant_id=None) as engine,
        client_for(10) as client,
    ):
        with engine.begin() as conn:
            conn.execute(
                insert(FinancialTransaction),
                [
                    dict(
                        transaction_type="receipt",
                        currency=code,
                        amount=amount,
                        tenant_id=tenant,
                        counterparty_id=user,
                    )
                    for code, amount, tenant, user in [
                        ("CNY", 100, 1, 10),
                        ("USD", 100, 1, 10),
                        ("USD", -5, 1, 10),
                        ("USD", 0, 1, 11),
                        ("USD", 777, 2, 12),
                    ]
                ],
            )
        result = client.get(SUMMARY).json()
        assert result["summary_currency"] == "CNY"
        assert result["summary"]["receipt"] == {
            "count": 4,
            "amount_cents": None,
            "by_currency": {
                "CNY": {"count": 1, "amount_cents": 10000},
                "USD": {"count": 3, "amount_cents": 9500},
            },
        }
        assert client.get(SUMMARY, params={"market_user_id": 11}).json()["summary"] == {
            "receipt": {
                "count": 1,
                "amount_cents": None,
                "by_currency": {"USD": {"count": 1, "amount_cents": 0}},
            }
        }
        listed = client.get("/api/finance/unified-ledger", params={"track": "receipt"}).json()
        assert sorted((row["currency"], row["amount_cents"]) for row in listed["items"]) == [
            ("CNY", 10000),
            ("USD", -500),
            ("USD", 0),
            ("USD", 10000),
        ]


def test_legacy_pipeline_currency_is_preserved(tmp_path, monkeypatch):
    with ledger_storage(tmp_path, monkeypatch, tenant_id=None), client_for(10) as client:
        document = {
            "market_user_id": 10,
            "invoice": {"amount_cents": 100},
            "payment": {"confirmed_at": "date", "amount_cents": 25, "currency": "USD"},
        }
        (tmp_path / "pipeline" / "10.json").write_text(json.dumps(document))
        assert client.get(SUMMARY).json()["summary"]["contract"] == {
            "count": 2,
            "amount_cents": None,
            "by_currency": {
                "CNY": {"count": 1, "amount_cents": 100},
                "USD": {"count": 1, "amount_cents": 25},
            },
        }
        rows = client.get("/api/finance/unified-ledger").json()["items"]
        assert {row["source_type"]: row["currency"] for row in rows} == {
            "crm_invoice": "CNY",
            "pipeline_payment": "USD",
        }
