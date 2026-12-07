"""Credit notes must reverse one posted sale in the original tenant's books."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy.orm import sessionmaker

from app.application import invoicing_service as invoices
from app.application.facades.tools_facade import execute_registered_workflow_tool
from app.db.db_base import Base
from app.db.models import JournalEntry, SalesOrder
from app.db.tenant_filter import install_tenant_filter
from app.domain.shared_services import accounting_services as accounting
from app.infrastructure.tenant_scope import tenant_scope
from tests.test_services.test_invoicing_service import _make_order


@pytest.fixture
def books(isolated_business_engine, monkeypatch):
    install_tenant_filter()
    Base.metadata.create_all(isolated_business_engine)
    factory = sessionmaker(bind=isolated_business_engine)
    monkeypatch.setattr(invoices, "get_db", factory.begin)
    monkeypatch.setattr(accounting, "get_db", factory.begin)
    with tenant_scope(7), factory() as db:
        order_id = _make_order(db, total=100).id
    return factory, order_id


def original(books, status):
    factory, order_id = books
    with tenant_scope(7), factory.begin() as db:
        order = db.get(SalesOrder, order_id)
        result = accounting.create_journal_entry(
            {
                "status": status,
                "reference_type": "sale",
                "reference_id": order_id,
                "lines": [
                    {"account_code": "1122", "debit": 100, "partner_id": order.customer_id},
                    {"account_code": "6001", "credit": 100},
                ],
            },
            db=db,
        )
        assert result["success"], result
        if status == "posted":
            order.invoice_status = "invoiced"
        return result["data"]["id"]


def read_books(books, entry_id):
    factory, order_id = books
    with tenant_scope(7), factory() as db:
        entries = db.query(JournalEntry).order_by(JournalEntry.id).all()
        balance = sum(
            (
                line.debit - line.credit
                for row in entries
                if row.status == "posted"
                for line in row.lines
                if line.account_code == "1122"
            ),
            Decimal("0"),
        )
        entry = db.get(JournalEntry, entry_id)
        return (
            entry.status,
            entry.reversed_at is not None,
            db.get(SalesOrder, order_id).invoice_status,
            balance,
            [row.reversed_of_id for row in entries if row.reversed_of_id is not None],
        )


@pytest.mark.parametrize("status", ["draft", "cancelled"])
def test_unposted_sale_is_neither_a_credit_source_nor_an_invoice_receipt(books, status):
    factory, order_id = books
    entry_id = original(books, status)
    unchanged = (status, False, "not_invoiced", Decimal("0"), [])
    assert read_books(books, entry_id) == unchanged
    with tenant_scope(7):
        result = execute_registered_workflow_tool("sales", "credit_note", {"order_id": order_id})
        assert result["success"] is False, result
        with factory.begin() as db:
            assert not accounting.create_credit_note_entry(entry_id, order_id=order_id, db=db)[
                "success"
            ]
        assert read_books(books, entry_id) == unchanged
        issued = invoices.invoice(order_id)
        assert issued["success"] is False and not issued.get("duplicate"), issued
    assert read_books(books, entry_id) == unchanged


def test_two_credit_requests_reverse_one_posted_sale(books):
    _, order_id = books
    entry_id = original(books, "posted")
    ready = Barrier(2)

    def post():
        with tenant_scope(7):
            ready.wait(timeout=10)
            return invoices.credit_note(order_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(post) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]
    assert sorted(row["success"] for row in results) == [False, True], results
    with tenant_scope(7):
        assert not invoices.credit_note(order_id)["success"]
    assert read_books(books, entry_id) == ("posted", True, "credit_note", Decimal("0"), [entry_id])


def test_foreign_tenant_and_wrong_order_cannot_reverse_original(books):
    factory, order_id = books
    entry_id = original(books, "posted")
    with tenant_scope(8), factory.begin() as db:
        assert not invoices.credit_note(order_id)["success"]
        assert not accounting.create_credit_note_entry(entry_id, db=db)["success"]
    with tenant_scope(7), factory.begin() as db:
        assert not accounting.create_credit_note_entry(entry_id, order_id=order_id + 1, db=db)[
            "success"
        ]
    assert read_books(books, entry_id) == ("posted", False, "invoiced", Decimal("100"), [])


def test_rejected_reversal_keeps_the_callers_transaction(books):
    factory, order_id = books
    entry_id = original(books, "posted")
    with tenant_scope(7), factory.begin() as db:
        # A historical line which the current writer cannot post. A failed validation
        # must release the reversal claim but preserve the caller's unrelated update.
        entry = db.get(JournalEntry, entry_id)
        entry.lines[0].account_code = None
        db.get(SalesOrder, order_id).customer_name = "Reconciled customer"
        db.flush()
        outcome = accounting.create_credit_note_entry(entry_id, order_id=order_id, db=db)
        assert not outcome["success"], outcome
    with tenant_scope(7), factory() as db:
        assert db.get(SalesOrder, order_id).customer_name == "Reconciled customer"
        assert db.get(JournalEntry, entry_id).reversed_at is None
        assert db.query(JournalEntry).count() == 1


def test_exception_after_counter_entry_flush_preserves_only_the_outer_work(books, monkeypatch):
    factory, order_id = books
    entry_id = original(books, "posted")
    real_writer = accounting.create_journal_entry

    def interrupted(data, *, db):
        assert real_writer(data, db=db)["success"]
        raise RuntimeError("posting interrupted")

    monkeypatch.setattr(accounting, "create_journal_entry", interrupted)
    with tenant_scope(7), factory.begin() as db:
        db.get(SalesOrder, order_id).customer_name = "Reconciled customer"
        with pytest.raises(RuntimeError, match="posting interrupted"):
            accounting.create_credit_note_entry(entry_id, order_id=order_id, db=db)
    assert read_books(books, entry_id) == ("posted", False, "invoiced", Decimal("100"), [])
    with tenant_scope(7), factory() as db:
        assert db.get(SalesOrder, order_id).customer_name == "Reconciled customer"
        assert db.query(JournalEntry).count() == 1
