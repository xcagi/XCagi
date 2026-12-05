"""收款、退款和冲销的权威服务：真实数据库与财务回执回归。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.application import payment_service as psvc
from app.application.sales_app_service import SalesAppService
from app.db.db_base import Base
from app.db.models import Customer, JournalEntry, JournalEntryLine, ReceivableAllocation, SalesOrder
from app.domain.shared_services import accounting_services as asvc
from app.infrastructure.tenant_scope import tenant_scope


@pytest.fixture(scope="function")
def db_session():
    """真实 sqlite 内存库会话。"""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def _override_get_db(monkeypatch, db_session):
    """模拟宿主会话边界：成功提交，异常回滚。"""

    @contextmanager
    def _get_db():
        try:
            yield db_session
            db_session.commit()
        except BaseException:
            db_session.rollback()
            raise

    monkeypatch.setattr(asvc, "get_db", _get_db)
    monkeypatch.setattr(psvc, "get_db", _get_db)
    yield


def _make_order(db, total, order_no: str = "SO-TEST-0001") -> SalesOrder:
    customer = Customer(customer_name="测试客户")
    db.add(customer)
    db.commit()
    db.refresh(customer)
    order = SalesOrder(
        order_no=order_no,
        customer_id=customer.id,
        customer_name=customer.customer_name,
        state="confirmed",
        status="confirmed",
        total_amount=total,
        paid_amount=0,
        payment_state="unpaid",
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def _allocations(db, order_id: int):
    return db.query(ReceivableAllocation).filter_by(sales_order_id=order_id).all()


class TestPayment:
    def test_payment_posts_cash_and_receivable(self, db_session):
        """收款过账 借现金1001 / 贷应收1122，并写入分配。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            result = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            assert result["success"] is True, result.get("message")

            alloc = result["data"]
            assert alloc["sales_order_id"] == order.id
            assert alloc["status"] == "partial"
            assert alloc["journal_entry_id"] is not None
            assert alloc["line_id"] is not None

    def test_full_payment_is_paid(self, db_session):
        """全额收款 → paid。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("500.00"))
            result = psvc.payment(sales_order_id=order.id, amount=Decimal("500.00"))
            assert result["success"] is True
            assert result["data"]["status"] == "paid"

            db_session.refresh(order)
            assert order.payment_state == "paid"

    def test_partial_payments_accumulate_to_paid(self, db_session):
        """多笔部分收款累计到全额 → paid，且各自分配保留。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            r1 = psvc.payment(sales_order_id=order.id, amount=Decimal("600.00"))
            r2 = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            assert r1["success"] is True and r1["data"]["status"] == "partial"
            assert r2["success"] is True and r2["data"]["status"] == "paid"

            allocations = _allocations(db_session, order.id)
            assert len(allocations) == 2
            db_session.refresh(order)
            assert order.paid_amount == Decimal("1000.00")
            assert order.payment_state == "paid"

    def test_overpayment_rejected(self, db_session):
        """累计收款超应收被拒。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            psvc.payment(sales_order_id=order.id, amount=Decimal("900.00"))
            result = psvc.payment(sales_order_id=order.id, amount=Decimal("200.00"))
            assert result["success"] is False
            assert "超应收" in result["message"]

            # 超收被拒后不新增分配
            assert len(_allocations(db_session, order.id)) == 1

    def test_same_request_key_idempotent(self, db_session):
        """同一请求键与载荷重复提交只产生一个分配。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            first = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"), idempotency_key="payment-1")
            second = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"), idempotency_key="payment-1")
            assert first["success"] is True
            assert second["success"] is True
            assert second.get("idempotent") is True

            allocations = _allocations(db_session, order.id)
            assert len(allocations) == 1

    def test_zero_amount_rejected(self, db_session):
        """金额必须大于 0。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("100.00"))
            assert psvc.payment(sales_order_id=order.id, amount=0)["success"] is False
            assert psvc.payment(sales_order_id=order.id, amount=Decimal("-1"))["success"] is False

    def test_missing_order(self, db_session):
        """订单不存在返回失败。"""
        with tenant_scope(1):
            result = psvc.payment(sales_order_id=999999, amount=Decimal("10"))
            assert result["success"] is False

    def test_payment_creates_balanced_journal_entry(self, db_session):
        """收款生成平衡凭证：借现金1001 / 贷应收1122，且应收行绑定 partner。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            result = psvc.payment(
                sales_order_id=order.id,
                amount=Decimal("400.00"),
                partner_id=order.customer_id,
                partner_name="租户客户",
            )
            assert result["success"] is True
            entry_id = result["data"]["journal_entry_id"]
            entry = db_session.query(JournalEntry).filter_by(id=entry_id).first()
            assert entry is not None
            assert entry.reference_type == "payment"
            assert entry.reference_id == order.id
            # 借贷平衡
            assert entry.debit_total == entry.credit_total == Decimal("400.00")
            codes = {(ln.account_code, float(ln.debit), float(ln.credit)) for ln in entry.lines}
            assert ("1001", 400.0, 0.0) in codes
            assert ("1122", 0.0, 400.0) in codes
            # 应收行绑定 partner
            recv_line = [ln for ln in entry.lines if ln.account_code == "1122"][0]
            assert recv_line.partner_id == order.customer_id


class TestRefund:
    def test_refund_posts_reverse_and_marks_refunded(self, db_session):
        """退款生成反向凭证并更新分配为 refunded。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            paid = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            alloc_id = paid["data"]["id"]
            original_entry_id = paid["data"]["journal_entry_id"]

            result = psvc.refund(allocation_id=alloc_id)
            assert result["success"] is True, result.get("message")
            assert result["data"]["status"] == "refunded"
            # 冲销分配经 reversed_of_id 关联原始分配，并承载反向凭证
            assert result["data"]["reversed_of_id"] == alloc_id
            assert result["data"]["journal_entry_id"] is not None
            assert result["data"]["journal_entry_id"] != original_entry_id
            # 原始分配亦标记为 refunded
            original = db_session.query(ReceivableAllocation).filter_by(id=alloc_id).first()
            assert original is not None
            assert original.status == "refunded"

            db_session.refresh(order)
            assert order.paid_amount == Decimal("0.00")
            assert order.payment_state == "unpaid"

    def test_refund_missing_allocation(self, db_session):
        """分配不存在返回失败。"""
        with tenant_scope(1):
            assert psvc.refund(allocation_id=999999)["success"] is False

    def test_refund_replay_has_original_receipt(self, db_session):
        """重复退款回读原始凭证，不再次记账。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            paid = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            psvc.refund(allocation_id=paid["data"]["id"])
            second = psvc.refund(allocation_id=paid["data"]["id"])
            assert second["success"] is True and second["idempotent"] is True
            assert len(_allocations(db_session, order.id)) == 2
            assert db_session.query(JournalEntry).count() == 2

    def test_partial_refund_recomputes_state(self, db_session):
        """部分退款后订单状态正确回落。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            psvc.payment(sales_order_id=order.id, amount=Decimal("600.00"))
            refund_alloc = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            psvc.refund(allocation_id=refund_alloc["data"]["id"])

            db_session.refresh(order)
            assert order.paid_amount == Decimal("600.00")
            assert order.payment_state == "partial"

    def test_full_refund_of_only_payment_returns_order_to_unpaid(self, db_session):
        """唯一一笔收款全额退款 → 订单回到 unpaid，且产生冲销分配行。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            paid = psvc.payment(sales_order_id=order.id, amount=Decimal("1000.00"))
            assert paid["data"]["status"] == "paid"
            psvc.refund(allocation_id=paid["data"]["id"])

            db_session.refresh(order)
            assert order.paid_amount == Decimal("0.00")
            assert order.payment_state == "unpaid"
            # 两条分配：原始 refunded + 冲销 reversal
            allocs = db_session.query(ReceivableAllocation).filter_by(sales_order_id=order.id).all()
            assert len(allocs) == 2
            reversal = [a for a in allocs if a.reference_type == "reversal"][0]
            assert reversal.status == "refunded"
            assert reversal.reversed_of_id == paid["data"]["id"]


class TestDecimalSafety:
    def test_registered_payment_preserves_decimal_input_and_retry_identity(self, db_session):
        from app.application.facades.tools_facade import execute_registered_workflow_tool

        with tenant_scope(1):
            order = _make_order(db_session, Decimal("300.00"))
            params = {"order_id": order.id, "idempotency_key": "exact-payment"}
            invalid = "100.00000000000000001"
            expected = psvc.payment(sales_order_id=order.id, amount=invalid)
            assert expected["success"] is False

            rejected = execute_registered_workflow_tool(
                "sales", "payment", {**params, "amount": invalid}
            )
            assert rejected == expected
            assert _allocations(db_session, order.id) == []
            assert db_session.query(JournalEntry).count() == 0
            assert order.paid_amount == Decimal("0.00")

            valid = {**params, "amount": "100.01"}
            paid = execute_registered_workflow_tool("sales", "payment", valid)
            replay = execute_registered_workflow_tool("sales", "payment", valid)
            assert paid["success"] and replay["success"] and replay["idempotent"]
            assert replay["data"]["id"] == paid["data"]["id"]
            assert len(_allocations(db_session, order.id)) == 1
            assert db_session.query(JournalEntry).count() == 1
            db_session.refresh(order)
            assert order.paid_amount == Decimal("100.01")

    def test_decimal_precision_kept(self, db_session):
        """金额比较使用 Decimal，避免浮点误差。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("0.30"))
            # 0.1 + 0.2 浮点会略大于 0.3，Decimal 应精确判为 paid
            psvc.payment(sales_order_id=order.id, amount=Decimal("0.10"))
            result = psvc.payment(sales_order_id=order.id, amount=Decimal("0.20"))
            assert result["success"] is True
            assert result["data"]["status"] == "paid"


class TestTenantIsolation:
    def test_tenant2_cannot_see_tenant1_allocations(self, db_session):
        """跨租户隔离：租户 2 查询不到租户 1 的收款分配。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            assert len(db_session.query(ReceivableAllocation).all()) == 1
        with tenant_scope(2):
            assert db_session.query(ReceivableAllocation).all() == []

    def test_tenant2_cannot_refund_tenant1_allocation(self, db_session):
        """跨租户隔离：租户 2 无法退款租户 1 的收款分配。"""
        with tenant_scope(1):
            order = _make_order(db_session, Decimal("1000.00"))
            paid = psvc.payment(sales_order_id=order.id, amount=Decimal("400.00"))
            alloc_id = paid["data"]["id"]
        with tenant_scope(2):
            result = psvc.refund(allocation_id=alloc_id)
            assert result["success"] is False
            assert "分配不存在" in result["message"]


def test_same_amount_without_key_creates_two_distinct_payments(db_session):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        first = psvc.payment(sales_order_id=order.id, amount="400.00")
        second = psvc.payment(sales_order_id=order.id, amount="400.00")
        assert first["success"] and second["success"]
        assert first["data"]["id"] != second["data"]["id"]
        assert len(_allocations(db_session, order.id)) == 2
        db_session.refresh(order)
        assert order.paid_amount == Decimal("800.00")


def test_reused_key_with_changed_payload_is_rejected(db_session):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        assert psvc.payment(
            sales_order_id=order.id, amount="400.00", idempotency_key="same-request"
        )["success"]
        result = psvc.payment(
            sales_order_id=order.id, amount="300.00", idempotency_key="same-request"
        )
        assert result["success"] is False
        assert result["code"] == "IDEMPOTENCY_CONFLICT"
        assert len(_allocations(db_session, order.id)) == 1


def test_partner_mismatch_is_rejected_without_posting(db_session):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        result = psvc.payment(
            sales_order_id=order.id, amount="100.00", partner_id=order.customer_id + 1
        )
        assert result["success"] is False
        assert result["code"] == "PAYMENT_PARTNER_MISMATCH"
        assert _allocations(db_session, order.id) == []
        assert db_session.query(JournalEntry).count() == 0


def test_journal_failure_leaves_order_and_allocations_unchanged(db_session, monkeypatch):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        monkeypatch.setattr(
            psvc, "create_journal_entry",
            lambda *args, **kwargs: {"success": False, "message": "journal failed"},
        )
        result = psvc.payment(sales_order_id=order.id, amount="100.00")
        assert result == {"success": False, "message": "journal failed"}
        assert _allocations(db_session, order.id) == []
        db_session.refresh(order)
        assert order.paid_amount == Decimal("0")
        assert order.payment_state == "unpaid"


def test_refund_fails_closed_when_original_receipt_is_unverifiable(db_session):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        paid = psvc.payment(sales_order_id=order.id, amount="100.00")
        assert paid["success"]
        alloc = db_session.get(ReceivableAllocation, paid["data"]["id"])
        alloc.line_id = None
        db_session.commit()
        result = psvc.refund(allocation_id=alloc.id)
        assert result["success"] is False
        assert result["code"] == "REFUND_RECEIPT_UNVERIFIED"
        assert len(_allocations(db_session, order.id)) == 1
        db_session.refresh(order)
        assert order.paid_amount == Decimal("100.00")


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "0.001", "bad"])
def test_invalid_amount_fails_before_database(amount):
    assert psvc.payment(sales_order_id=1, amount=amount)["success"] is False


def test_payment_value_and_line_lookup_contract():
    assert psvc._to_decimal(None) == 0
    assert psvc._to_decimal(2.5) == Decimal("2.5")
    assert psvc._compute_status(Decimal("0"), Decimal("10")) == "unpaid"
    assert psvc._compute_status(Decimal("2"), Decimal("10")) == "partial"
    assert psvc._compute_status(Decimal("10"), Decimal("10")) == "paid"
    assert psvc._find_line_id({}, "1122") is None
    assert psvc._find_line_id({"lines": [{"account_code": "1122", "id": 8}]}, "1122") == 8


def test_payment_uses_caller_owned_transaction(db_session):
    with tenant_scope(1):
        order = _make_order(db_session, Decimal("1000.00"))
        order_id = order.id
        result = psvc.payment(sales_order_id=order_id, amount="100.00", db=db_session)
        assert result["success"]
        db_session.rollback()
        assert _allocations(db_session, order_id) == []
        assert db_session.query(JournalEntry).count() == 0
        db_session.refresh(order)
        assert order.paid_amount == Decimal("0")


@pytest.fixture
def legacy_receipts(db_session):
    # Load a snapshot independently of today's payment and refund writers.
    sql = Path(__file__).parents[1] / "fixtures" / "legacy_sales_receipts.sql"
    sqlite = db_session.connection().connection.driver_connection
    sqlite.executescript(sql.read_text(encoding="utf-8"))
    return SalesAppService()


def _ledger_rows(db_session):
    tables = (ReceivableAllocation, JournalEntry, JournalEntryLine)
    return [db_session.execute(select(t.__table__).order_by(t.id)).all() for t in tables]


def test_customer_bound_legacy_receipt_remains_refundable(db_session, legacy_receipts):
    with tenant_scope(1):
        first = legacy_receipts.payment(1, "100.00", idempotency_key="new-installment")
        assert first["success"] and first["data"]["id"] != 1
        order = db_session.get(SalesOrder, 1)
        order.updated_at = datetime(2001, 1, 1)
        db_session.commit()
        retry = legacy_receipts.payment(1, "100.00", idempotency_key="new-installment")
        db_session.refresh(order)
        assert order.updated_at == datetime(2001, 1, 1)
        assert retry["success"] and retry["idempotent"]
        assert retry["data"]["id"] == first["data"]["id"]

        reversal = legacy_receipts.refund(1)
        replay = legacy_receipts.refund(1)
        assert reversal["success"] and reversal["data"]["reversed_of_id"] == 1
        assert replay["success"] and replay["idempotent"] and replay["data"]["id"] == 1
        db_session.refresh(order)
        assert order.updated_at > datetime(2001, 1, 1)
        assert (order.paid_amount, order.payment_state) == (Decimal("100.00"), "partial")
        assert len(_allocations(db_session, order.id)) == 3
        assert db_session.query(JournalEntry).count() == 6  # Four fixture entries plus two new.


@pytest.mark.parametrize(
    ("order_id", "receipt_id"), [(2, 2), (3, 3)], ids=["unbound-payment", "unbound-reversal"]
)
def test_legacy_receipts_without_customer_evidence_preserve_ledger(
    db_session, legacy_receipts, order_id, receipt_id
):
    def snapshot():
        return (
            _ledger_rows(db_session),
            db_session.execute(
                select(SalesOrder.__table__).where(
                    SalesOrder.id == order_id
                )
            ).one(),
        )

    with tenant_scope(1):
        order = db_session.get(SalesOrder, order_id)
        order.updated_at = datetime(2001, 1, 1)
        db_session.commit()
        before = snapshot()
        payment = legacy_receipts.payment(order_id, "100.00", idempotency_key="new-installment")
        assert not payment["success"] and payment["code"] == "PAYMENT_RECEIPT_UNVERIFIED"
        assert payment["retryable"] is False
        assert snapshot() == before

        refund = legacy_receipts.refund(receipt_id)
        assert not refund["success"] and refund["code"] == "REFUND_RECEIPT_UNVERIFIED"
        assert refund["retryable"] is False
        assert snapshot() == before


def test_legacy_receipt_without_order_refuses_refund_without_writing(db_session, legacy_receipts):
    with tenant_scope(1):
        receipt = db_session.get(ReceivableAllocation, 1)
        receipt.sales_order_id = None
        receipt.updated_at = datetime(2001, 1, 1)
        db_session.commit()
        before = _ledger_rows(db_session)

        sqlite = db_session.connection().connection.driver_connection
        statements = []
        sqlite.set_trace_callback(statements.append)
        try:
            result = legacy_receipts.refund(receipt.id)
        finally:
            sqlite.set_trace_callback(None)

        assert result["success"] is False and result["code"] == "REFUND_RECEIPT_UNVERIFIED"
        assert result["retryable"] is False
        writes = [
            sql for sql in statements
            if sql.lstrip().upper().startswith(("UPDATE ", "INSERT ", "DELETE ", "REPLACE "))
        ]
        assert _ledger_rows(db_session) == before, writes
        assert not writes
