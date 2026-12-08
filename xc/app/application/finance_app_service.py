"""财务应用服务：出货与采购派生看板，以及手工凭证。"""

from __future__ import annotations

import logging
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import and_, case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import contains_eager

from app.db.models.finance import FinancialTransaction
from app.db.models.purchase import PurchaseOrder, Supplier
from app.db.models.shipment import ShipmentRecord
from app.db.session import get_db
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.time import as_date, utc_now_naive

logger = logging.getLogger(__name__)


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return float(v)
    return float(v)


_FINAL_FINANCE_STATUSES = frozenset({"posted", "completed", "paid", "settled", "reconciled"})


def _valid_finance_amount(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("财务金额必须是大于零的两位小数")
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            raise ValueError("财务金额必须是大于零的两位小数")
        # Match the FinancialTransaction Numeric(12, 2) storage contract on both engines.
        if amount > Decimal("9999999999.99"):
            raise ValueError("财务金额不得超过 9999999999.99")
        return amount
    except (TypeError, InvalidOperation) as exc:
        raise ValueError("财务金额必须是大于零的两位小数") from exc


def _same_financial_posting(
    posted: FinancialTransaction, data: dict[str, Any], amount: Decimal
) -> bool:
    return (
        Decimal(str(posted.amount)) == amount
        and posted.currency == data.get("currency", "CNY")
        and ("counterparty_id" not in data or posted.counterparty_id == data.get("counterparty_id"))
        and (
            "counterparty_name" not in data
            or posted.counterparty_name == data.get("counterparty_name")
        )
    )


def _posted_financial_transaction(db, transaction_type, reference_type, reference_id):
    if not reference_type or reference_id in (None, ""):
        return None
    query = db.query(FinancialTransaction).filter(
        FinancialTransaction.transaction_type == transaction_type,
        FinancialTransaction.reference_type == reference_type,
        FinancialTransaction.reference_id == reference_id,
    )
    from app.infrastructure.tenant_scope import current_tenant_id

    tenant_id = current_tenant_id()
    if tenant_id is not None:
        query = query.filter(FinancialTransaction.tenant_id == tenant_id)
    return query.first()


def _finance_commit_unconfirmed(receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": False,
        "outcome": "unknown",
        "retryable": False,
        "reconciliation_required": True,
        "error_code": "finance_commit_unconfirmed",
        "candidate_transaction_id": receipt["id"],
        "message": "财务流水提交结果待核对，请核对原任务及候选流水，勿重复提交。",
    }


def _committed_finance_receipt(action: str, receipt: dict[str, Any]) -> dict[str, Any]:
    accepted = False
    try:
        from app.neuro_bus.application_neuro_bridge import neuro_notify_transaction_changed

        accepted = neuro_notify_transaction_changed(
            action,
            transaction_id=receipt["id"],
            amount=float(receipt.get("amount") or 0),
            txn_type=receipt.get("transaction_type") or "",
        ) is True
    except RECOVERABLE_ERRORS:
        logger.debug("neuro_notify_transaction_changed skipped", exc_info=True)
    return {
        "success": True,
        "data": receipt,
        "event_delivery": {"status": "queued" if accepted else "unconfirmed"},
    }


class FinanceAppService:
    """财务应用服务"""

    # ── 财务看板 ─────────────────────────────────────────────────

    def get_dashboard(
        self,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
    ) -> dict[str, Any]:
        """财务总览：收入、成本、应收、应付、毛利。"""
        with get_db() as db:
            # 销售收入（出货单金额汇总）
            shipment_q = db.query(func.sum(ShipmentRecord.amount))
            if start_date:
                shipment_q = shipment_q.filter(ShipmentRecord.created_at >= start_date)
            if end_date:
                shipment_q = shipment_q.filter(ShipmentRecord.created_at <= end_date)
            total_revenue = _to_float(shipment_q.scalar()) or 0.0

            # 采购成本（采购订单实际支付额）
            purchase_q = db.query(func.sum(PurchaseOrder.paid_amount))
            if start_date:
                purchase_q = purchase_q.filter(PurchaseOrder.order_date >= as_date(start_date))
            if end_date:
                purchase_q = purchase_q.filter(PurchaseOrder.order_date <= as_date(end_date))
            total_cost = _to_float(purchase_q.scalar()) or 0.0

            # 应付款（采购订单中 total_amount - paid_amount，状态非 cancelled）
            # A missing payment has always meant zero in the order detail. A
            # missing order total makes the aggregate unknown; SUM alone drops it.
            outstanding = PurchaseOrder.total_amount - func.coalesce(PurchaseOrder.paid_amount, 0)
            ap_q = db.query(
                case(
                    (
                        func.count(PurchaseOrder.id) == func.count(PurchaseOrder.total_amount),
                        func.coalesce(func.sum(outstanding), 0),
                    ),
                    else_=None,
                )
            ).filter(PurchaseOrder.status.notin_(["cancelled", "completed"]))
            total_payable = _to_float(ap_q.scalar())

            manual_q = db.query(
                FinancialTransaction.currency,
                FinancialTransaction.transaction_type,
                func.sum(FinancialTransaction.amount),
            ).filter(
                FinancialTransaction.status == "completed",
                FinancialTransaction.transaction_type.in_(("receipt", "payment")),
            )
            if start_date:
                manual_q = manual_q.filter(FinancialTransaction.transaction_date >= start_date)
            if end_date:
                manual_q = manual_q.filter(FinancialTransaction.transaction_date <= end_date)
            manual_by_currency: dict[str, dict[str, float]] = {}
            for currency, kind, amount in manual_q.group_by(
                FinancialTransaction.currency, FinancialTransaction.transaction_type
            ).all():
                if not currency or not currency.strip():
                    return {
                        "success": False,
                        "error_code": "manual_currency_missing",
                        "message": "所选期间有手工收付款缺少币种，无法汇总。",
                    }
                totals = manual_by_currency.setdefault(currency, {"receipt": 0.0, "payment": 0.0})
                totals[kind] = float(amount)
            cny = manual_by_currency.get("CNY", {})

            gross_profit = total_revenue - total_cost
            gross_margin = (gross_profit / total_revenue * 100) if total_revenue else 0.0

            return {
                "success": True,
                "data": {
                    "total_revenue": total_revenue,
                    "total_cost": total_cost,
                    "gross_profit": round(gross_profit, 2),
                    "gross_margin_pct": round(gross_margin, 2),
                    "total_payable": total_payable,
                    "manual_receipt": cny.get("receipt", 0.0),
                    "manual_payment": cny.get("payment", 0.0),
                    "manual_currency": "CNY",
                    "manual_by_currency": manual_by_currency,
                    "period": {
                        "start": start_date.isoformat() if start_date else None,
                        "end": end_date.isoformat() if end_date else None,
                    },
                },
            }

    # ── 应收账款 ─────────────────────────────────────────────────

    def get_receivables(
        self,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        status: str | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> dict[str, Any]:
        """应收账款列表（来自 FinancialTransaction receivable 类型）。"""
        with get_db() as db:
            q = db.query(FinancialTransaction).filter(
                FinancialTransaction.transaction_type.in_(["receivable", "receipt"])
            )
            if start_date:
                q = q.filter(FinancialTransaction.transaction_date >= start_date)
            if end_date:
                q = q.filter(FinancialTransaction.transaction_date <= end_date)
            if status:
                q = q.filter(FinancialTransaction.status == status)

            total = q.count()
            items = (
                q.order_by(
                    FinancialTransaction.transaction_date.desc(), FinancialTransaction.id.desc()
                )
                .offset((page - 1) * per_page)
                .limit(per_page)
                .all()
            )
            return {
                "success": True,
                "data": [i.to_dict() for i in items],
                "total": total,
                "page": page,
                "per_page": per_page,
            }

    # ── 应付账款 ─────────────────────────────────────────────────

    def get_payables(
        self,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        status: str | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> dict[str, Any]:
        """应付账款列表（来自采购订单 + FinancialTransaction payable 类型）。"""
        with get_db() as db:
            q = (
                db.query(PurchaseOrder)
                .join(Supplier, PurchaseOrder.supplier_id == Supplier.id, isouter=True)
                .filter(PurchaseOrder.status.notin_(["cancelled"]))
            )

            if start_date:
                q = q.filter(PurchaseOrder.order_date >= as_date(start_date))
            if end_date:
                q = q.filter(PurchaseOrder.order_date <= as_date(end_date))
            if status:
                q = q.filter(PurchaseOrder.status == status)

            total = q.count()
            orders = (
                q.options(contains_eager(PurchaseOrder.supplier))
                .order_by(PurchaseOrder.order_date.desc(), PurchaseOrder.id.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
                .all()
            )

            data = []
            for o in orders:
                data.append(
                    {
                        "id": o.id,
                        "order_no": o.order_no,
                        "supplier_name": o.supplier.name if o.supplier else None,
                        "total_amount": _to_float(o.total_amount),
                        "paid_amount": _to_float(o.paid_amount),
                        "outstanding": (
                            _to_float(o.total_amount - (o.paid_amount or 0))
                            if o.total_amount is not None
                            else None
                        ),
                        "status": o.status,
                        "order_date": o.order_date.isoformat() if o.order_date else None,
                        "delivery_date": o.delivery_date.isoformat() if o.delivery_date else None,
                    }
                )

            return {
                "success": True,
                "data": data,
                "total": total,
                "page": page,
                "per_page": per_page,
            }

    # ── 收支流水（手工凭证 CRUD）────────────────────────────────────

    def list_transactions(
        self,
        transaction_type: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        status: str | None = None,
        page: int = 1,
        per_page: int = 20,
    ) -> dict[str, Any]:
        with get_db() as db:
            q = db.query(FinancialTransaction)
            if transaction_type:
                q = q.filter(FinancialTransaction.transaction_type == transaction_type)
            if start_date:
                q = q.filter(FinancialTransaction.transaction_date >= start_date)
            if end_date:
                q = q.filter(FinancialTransaction.transaction_date <= end_date)
            if status:
                q = q.filter(FinancialTransaction.status == status)

            total = q.count()
            items = (
                q.order_by(
                    FinancialTransaction.transaction_date.desc(), FinancialTransaction.id.desc()
                )
                .offset((page - 1) * per_page)
                .limit(per_page)
                .all()
            )
            return {
                "success": True,
                "data": [i.to_dict() for i in items],
                "total": total,
                "page": page,
                "per_page": per_page,
            }

    def get_transaction(self, txn_id: int) -> dict[str, Any]:
        with get_db() as db:
            txn = db.query(FinancialTransaction).filter(FinancialTransaction.id == txn_id).first()
            if not txn:
                return {"success": False, "message": "凭证不存在"}
            return {"success": True, "data": txn.to_dict()}

    def create_transaction(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            amount = _valid_finance_amount(data["amount"])
        except (KeyError, ValueError) as exc:
            return {"success": False, "message": str(exc)}
        receipt = None
        reference_type = reference_id = None
        try:
            with get_db() as db:
                reference_type = data.get("reference_type")
                reference_id = data.get("reference_id")
                if isinstance(reference_id, str) and reference_id.isdigit():
                    reference_id = int(reference_id)
                if reference_type and reference_id not in (None, ""):
                    posted = _posted_financial_transaction(
                        db,
                        data["transaction_type"],
                        reference_type,
                        reference_id,
                    )
                    if posted is not None:
                        if not _same_financial_posting(posted, data, amount):
                            return {
                                "success": False,
                                "error_code": "finance_reference_conflict",
                                "message": "该业务单据已有不同金额、币种或交易方的原始流水",
                            }
                        return {
                            "success": True,
                            "message": "该业务单据已登记，未重复入账",
                            "data": posted.to_dict(),
                        }
                txn = FinancialTransaction(
                    transaction_type=data["transaction_type"],
                    amount=amount,
                    currency=data.get("currency", "CNY"),
                    reference_type=reference_type,
                    reference_id=reference_id,
                    description=data.get("description"),
                    transaction_date=_parse_dt(data.get("transaction_date")) or utc_now_naive(),
                    due_date=_parse_dt(data.get("due_date")),
                    status=data.get("status", "pending"),
                    counterparty_name=data.get("counterparty_name"),
                    counterparty_id=data.get("counterparty_id"),
                    created_by=data.get("created_by"),
                )
                db.add(txn)
                db.flush()
                db.refresh(txn)
                receipt = txn.to_dict()
        except IntegrityError:
            # The original unit of work rolled back; read the winning reference
            # in a new, equally tenant-scoped session.
            try:
                with get_db() as db:
                    raced = _posted_financial_transaction(
                        db, data["transaction_type"], reference_type, reference_id
                    )
                    if raced is None:
                        raise
                    if not _same_financial_posting(raced, data, amount):
                        return {
                            "success": False,
                            "error_code": "finance_reference_conflict",
                            "message": "并发写入的原始流水与本请求金额、币种或交易方冲突",
                        }
                    return {
                        "success": True,
                        "message": "该业务单据已登记，未重复入账",
                        "data": raced.to_dict(),
                    }
            except RECOVERABLE_ERRORS as e:
                logger.error("finance reference read failed: %s", e)
                return {"success": False, "message": str(e)}
        except RECOVERABLE_ERRORS as e:
            if receipt is not None:
                return _finance_commit_unconfirmed(receipt)
            logger.error("create_transaction failed: %s", e)
            return {"success": False, "message": str(e)}

        return _committed_finance_receipt("created", receipt)

    def update_transaction(self, txn_id: int, data: dict[str, Any]) -> dict[str, Any]:
        if data.get("amount") is not None:
            try:
                _valid_finance_amount(data["amount"])
            except ValueError as exc:
                return {"success": False, "message": str(exc)}
        receipt = None
        try:
            with get_db() as db:
                txn = (
                    db.query(FinancialTransaction)
                    .filter(FinancialTransaction.id == txn_id)
                    .with_for_update()
                    .first()
                )
                if not txn:
                    return {"success": False, "message": "凭证不存在"}
                if txn.journal_entry_id is not None or txn.status in _FINAL_FINANCE_STATUSES:
                    return {
                        "success": False,
                        "message": "已过账或已关联会计凭证的财务流水不可直接修改，请走冲销",
                    }
                if (
                    txn.reference_type
                    and txn.reference_id is not None
                    and any(
                        key in data
                        for key in ("amount", "currency", "reference_type", "reference_id")
                    )
                ):
                    return {
                        "success": False,
                        "message": "业务单据绑定的金额、币种及原单据引用不可改写",
                    }
                if data.get("status") in _FINAL_FINANCE_STATUSES:
                    return {
                        "success": False,
                        "message": "财务流水不能直接标记已过账，需原财务记账流程",
                    }

                updatable = {
                    "amount",
                    "currency",
                    "description",
                    "status",
                    "due_date",
                    "transaction_date",
                    "counterparty_name",
                    "counterparty_id",
                    "reference_type",
                    "reference_id",
                }
                for k, v in data.items():
                    if k in updatable and v is not None:
                        if k == "amount":
                            v = _valid_finance_amount(v)
                        elif k in ("transaction_date", "due_date"):
                            v = _parse_dt(v)
                        setattr(txn, k, v)
                txn.updated_at = utc_now_naive()
                db.flush()
                db.refresh(txn)
                receipt = txn.to_dict()
        except RECOVERABLE_ERRORS as e:
            if receipt is not None:
                return _finance_commit_unconfirmed(receipt)
            logger.error("update_transaction failed: %s", e)
            return {"success": False, "message": str(e)}

        return _committed_finance_receipt("updated", receipt)

    def delete_transaction(self, txn_id: int) -> dict[str, Any]:
        with get_db() as db:
            try:
                txn = (
                    db.query(FinancialTransaction)
                    .filter(FinancialTransaction.id == txn_id)
                    .with_for_update()
                    .first()
                )
                if not txn:
                    return {"success": False, "message": "凭证不存在"}
                if (
                    txn.journal_entry_id is not None
                    or txn.status in _FINAL_FINANCE_STATUSES
                    or (txn.reference_type and txn.reference_id is not None)
                ):
                    return {
                        "success": False,
                        "message": "已过账或有关联单据的流水禁止硬删除，请走原会计冲销",
                    }
                _txn_id = txn.id
                _txn_amount = float(txn.amount or 0)
                _txn_type = txn.transaction_type or ""
                db.delete(txn)
                db.commit()
                try:
                    from app.neuro_bus.application_neuro_bridge import (
                        neuro_notify_transaction_changed,
                    )

                    neuro_notify_transaction_changed(
                        "updated",
                        transaction_id=_txn_id,
                        amount=_txn_amount,
                        txn_type=_txn_type,
                    )
                except RECOVERABLE_ERRORS:
                    logger.debug("neuro_notify_transaction_changed skipped", exc_info=True)
                return {"success": True, "message": "凭证已删除"}
            except RECOVERABLE_ERRORS as e:
                db.rollback()
                logger.error("delete_transaction failed: %s", e)
                return {"success": False, "message": str(e)}

    # ── 月度趋势 ────────────────────────────────────────────────

    def get_monthly_trend(self, year: int | None = None) -> dict[str, Any]:
        """按月统计收入/支出趋势（最近12个月）。"""
        import calendar

        target_year = year or utc_now_naive().year
        year_start = date(target_year, 1, 1)
        year_end = date(target_year, 12, 31)
        month_bounds = [
            (date(target_year, m, 1), date(target_year, m, calendar.monthrange(target_year, m)[1]))
            for m in range(1, 13)
        ]
        # SQLite date extraction can round the last microsecond into the next
        # month. Use the original inclusive bounds on both database engines.
        shipment_month = case(
            *(
                (
                    and_(
                        ShipmentRecord.created_at >= datetime.combine(start, time.min),
                        ShipmentRecord.created_at <= datetime.combine(end, time.max),
                    ),
                    m,
                )
                for m, (start, end) in enumerate(month_bounds, 1)
            )
        )
        purchase_month = case(
            *(
                (and_(PurchaseOrder.order_date >= start, PurchaseOrder.order_date <= end), m)
                for m, (start, end) in enumerate(month_bounds, 1)
            )
        )
        with get_db() as db:
            revenue_by_month = dict(
                db.query(shipment_month, func.sum(ShipmentRecord.amount))
                .filter(
                    ShipmentRecord.created_at >= datetime.combine(year_start, time.min),
                    ShipmentRecord.created_at <= datetime.combine(year_end, time.max),
                )
                .group_by(shipment_month)
                .all()
            )
            cost_by_month = dict(
                db.query(purchase_month, func.sum(PurchaseOrder.paid_amount))
                .filter(
                    PurchaseOrder.order_date >= year_start,
                    PurchaseOrder.order_date <= year_end,
                )
                .group_by(purchase_month)
                .all()
            )
            months = []
            for m in range(1, 13):
                revenue = _to_float(revenue_by_month.get(m)) or 0.0
                cost = _to_float(cost_by_month.get(m)) or 0.0
                months.append(
                    {
                        "month": f"{target_year}-{m:02d}",
                        "revenue": revenue,
                        "cost": cost,
                        "profit": round(revenue - cost, 2),
                    }
                )
            return {"success": True, "data": months, "year": target_year}


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None
