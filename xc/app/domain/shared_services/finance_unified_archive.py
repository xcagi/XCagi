"""财务统一归档：CRM 发票 + pipeline 凭证 → financial_transactions / 本地索引。"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _whole_cents(value: object) -> int:
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    raise ValueError("财务凭证金额必须是整数分")


def _payment_cents(payment: dict[str, Any]) -> int:
    amount = payment.get("contract_amount_cents")
    return _whole_cents(payment.get("amount_cents") if amount is None else amount)


def _ledger_item_from_invoice(inv: dict[str, Any]) -> dict[str, Any]:
    amount = inv.get("amount_cents")
    if amount is None:
        # Only the historical invoice display accepts the unitless field.
        amount = inv.get("amount")
        if type(amount) is float and amount.is_integer():
            amount = int(amount)
    cents = 0 if amount is None else _whole_cents(amount)
    return {
        "source_type": "crm_invoice",
        "source_id": inv.get("id"),
        "track": "contract",
        "amount_cents": cents,
        "currency": inv.get("currency", "CNY"),
        "status": str(inv.get("status") or "issued"),
        "invoice_no": str(inv.get("invoice_no") or ""),
        "payment_ref": str(inv.get("payment_reference") or ""),
        "occurred_at": str(inv.get("issued_at") or inv.get("created_at") or ""),
        "label": str(inv.get("label") or inv.get("invoice_no") or "CRM 账单"),
        "market_user_id": inv.get("market_user_id"),
        # An invoice is a source document, not a verified payment or profit.
        "document_only": True,
        "settlement_verified": False,
    }


def _ledger_tenant_id() -> int:
    from app.domain.context.current_request import TenantScopeError, current_tenant_id

    tenant_id = current_tenant_id()
    if tenant_id is None or tenant_id <= 0:
        raise TenantScopeError("财务台账需要已验证的企业范围")
    return tenant_id


def _ledger_market_accounts(tenant_id: int, market_user_id: int | None) -> set[int]:
    from app.db import HostSessionLocal
    from app.db.models.user import User

    with HostSessionLocal() as db:
        accounts = db.query(User.market_user_id).filter(
            User.tenant_id == tenant_id, User.is_active.is_(True), User.market_user_id > 0
        )
        if market_user_id is not None:
            accounts = accounts.filter(User.market_user_id == market_user_id)
        return {row[0] for row in accounts}


def _pipeline_records(doc: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    owner = doc["market_user_id"]
    for kind in ("invoice", "payment"):
        record = doc.get(kind)
        if record is None:
            continue
        if not isinstance(record, dict):
            raise ValueError("财务凭证格式无效")
        reported_owner = record.get("market_user_id", owner)
        if type(reported_owner) not in (int, str) or str(reported_owner) != str(owner):
            raise ValueError("财务凭证的客户归属不一致")
        if record and (kind == "invoice" or record.get("confirmed_at")):
            yield kind, record


def _items_from_pipeline(market_user_ids: set[int], *, limit: int) -> list[dict[str, Any]]:
    from app.domain.shared_services.user_cs_pipeline import _iter_pipeline_docs

    if not market_user_ids:
        return []
    items: list[dict[str, Any]] = []
    for doc in _iter_pipeline_docs(market_user_ids=market_user_ids):
        uid = int(doc["market_user_id"])
        for kind, record in _pipeline_records(doc):
            if kind == "invoice":
                items.append(_ledger_item_from_invoice({**record, "market_user_id": uid}))
                continue
            items.append(
                {
                    "source_type": "pipeline_payment",
                    "source_id": uid,
                    "track": "contract",
                    "amount_cents": _payment_cents(record),
                    "currency": record.get("currency", "CNY"),
                    "status": str(record.get("status") or "paid"),
                    "payment_ref": str(record.get("reference") or ""),
                    "occurred_at": str(record["confirmed_at"]),
                    "label": str(
                        doc.get("erp_customer_name") or doc.get("username") or f"客户{uid}"
                    ),
                    "market_user_id": uid,
                }
            )
        if len(items) >= limit:
            break
    return items[:limit]


def _ledger_track_expression(transaction_type):
    """Canonical SQL track, shared by ledger filtering, projection and totals."""
    from sqlalchemy import func

    return func.coalesce(func.nullif(transaction_type, ""), "manual")


def _items_from_db(
    market_user_id: int | None, *, tenant_id: int, track: str | None, limit: int
) -> list[dict[str, Any]]:
    from app.db import SessionLocal
    from app.db.models.finance import FinancialTransaction

    items: list[dict[str, Any]] = []
    ledger_track = _ledger_track_expression(FinancialTransaction.transaction_type)
    with SessionLocal() as db:
        q = (
            db.query(FinancialTransaction, ledger_track)
            .filter(FinancialTransaction.tenant_id == tenant_id)
            .order_by(FinancialTransaction.transaction_date.desc())
        )
        if market_user_id is not None:
            q = q.filter(FinancialTransaction.counterparty_id == int(market_user_id))
        if track:
            q = q.filter(ledger_track == track)
        rows = q.limit(limit).all()
        for row, normalized_track in rows:
            cents = int(Decimal(str(row.amount or 0)) * 100)
            entry = {
                "source_type": "financial_transaction",
                "source_id": row.id,
                "track": normalized_track,
                "currency": row.currency,
                "amount_cents": cents,
                "status": str(row.status or ""),
                "invoice_no": "",
                "payment_ref": str(row.reference_id or ""),
                "occurred_at": row.transaction_date.isoformat() if row.transaction_date else "",
                "label": str(row.description or row.transaction_type or ""),
                "market_user_id": row.counterparty_id,
                "document_only": row.reference_type == "crm_invoice",
                "settlement_verified": False,
            }
            items.append(entry)
    return items


def list_ledger(
    *,
    market_user_id: int | None = None,
    track: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    from app.domain.shared_services.user_cs_crm_store import list_invoices_for_users

    tenant_id = _ledger_tenant_id()
    cap = max(1, min(int(limit), 2000))
    db_items = _items_from_db(market_user_id, tenant_id=tenant_id, track=track, limit=cap)
    if db_items or track not in (None, "contract"):
        return db_items
    # Older invoice stores have no tenant column. Filter their reads by verified ownership.
    owned = _ledger_market_accounts(tenant_id, market_user_id)
    if not owned:
        return []
    rows = list_invoices_for_users(owned, limit=cap)
    if rows:
        return [_ledger_item_from_invoice(row) for row in rows]
    return _items_from_pipeline(owned, limit=cap)


def _track_summary(by_currency: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Keep the original CNY result; other units must be read by currency."""
    if any(not isinstance(code, str) or not code.strip() for code in by_currency):
        raise ValueError("台账流水缺少币种")
    if by_currency.keys() == {"CNY"}:
        return by_currency["CNY"]
    return {
        "count": sum(group["count"] for group in by_currency.values()),
        "amount_cents": None,
        "by_currency": by_currency,
    }


def summarize_ledger(*, market_user_id: int | None = None) -> dict[str, Any]:
    from sqlalchemy import BigInteger, case, cast, func

    from app.db import SessionLocal
    from app.db.models.finance import FinancialTransaction
    from app.domain.shared_services.user_cs_crm_store import summarize_invoices_for_users
    from app.domain.shared_services.user_cs_pipeline import _iter_pipeline_docs

    tenant_id = _ledger_tenant_id()

    txn = FinancialTransaction
    track = _ledger_track_expression(txn.transaction_type)
    # Sum integer cents, including refunds. SQLite stores NUMERIC values as
    # binary numbers, so round at the declared two-decimal row scale first.
    cents = cast(func.round(txn.amount * 100), BigInteger)
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            # SQLite affinity also permits text or out-of-range REAL in a NUMERIC(12, 2) field.
            supported = func.typeof(txn.amount).in_(("integer", "real")) & txn.amount.between(
                Decimal("-9999999999.99"), Decimal("9999999999.99")
            )
            cents = case((supported, cents))
        query = db.query(
            track, txn.currency, func.count(txn.id), func.count(cents), func.sum(cents)
        ).filter(txn.tenant_id == tenant_id)
        if market_user_id is not None:
            query = query.filter(txn.counterparty_id == market_user_id)
        totals = query.group_by(track, txn.currency).all()
    if totals:
        by_track: dict[str, dict[str, dict[str, int]]] = {}
        for key, currency, count, valid_count, amount in totals:
            if count != valid_count:
                raise ValueError("台账流水金额无效")
            by_track.setdefault(key, {})[currency] = {"count": count, "amount_cents": int(amount)}
        return {key: _track_summary(groups) for key, groups in by_track.items()}

    # Legacy sources identify customers by market account, without a tenant
    # column. Resolve active ownership before reading any financial documents.
    owned = _ledger_market_accounts(tenant_id, market_user_id)
    if not owned:
        return {}
    invoice_count, invoice_cents = summarize_invoices_for_users(owned)
    if invoice_count:
        return {"contract": {"count": invoice_count, "amount_cents": invoice_cents}}

    by_currency: dict[str, dict[str, int]] = {}
    for doc in _iter_pipeline_docs(market_user_ids=owned):
        for kind, record in _pipeline_records(doc):
            cents_value = (
                _payment_cents(record)
                if kind == "payment"
                else _whole_cents(record.get("amount_cents"))
            )
            group = by_currency.setdefault(
                record.get("currency", "CNY"), {"count": 0, "amount_cents": 0}
            )
            group["count"] += 1
            group["amount_cents"] += cents_value
    return {"contract": _track_summary(by_currency)} if by_currency else {}


def _invoice_archive_existing(
    db: Any,
    tenant_id: int,
    invoice_id: int,
    *,
    amount: Decimal,
    status: str,
    counterparty_id: int | None,
    occurred_at: datetime,
    description: str,
) -> dict[str, Any] | None:
    """An exact replay may reuse the original row; drift requires review."""
    from app.db.models.finance import FinancialTransaction

    row = (
        db.query(FinancialTransaction)
        .filter(
            FinancialTransaction.tenant_id == tenant_id,
            FinancialTransaction.transaction_type == "contract",
            FinancialTransaction.reference_type == "crm_invoice",
            FinancialTransaction.reference_id == invoice_id,
        )
        .one_or_none()
    )
    if row is None:
        return None
    if (
        row.amount != amount
        or row.currency != "CNY"
        or row.status != status
        or row.counterparty_id != counterparty_id
        or row.transaction_date != occurred_at
        or row.description != description
    ):
        return {"archived": False, "reason_code": "invoice_archive_conflict"}
    return {"archived": True, "transaction_id": row.id, "idempotent": True}


def _crm_market_user_owned(tenant_id: int, market_user_id: int) -> bool:
    """Original invoice must map to an active host account in this tenant."""
    from app.db import HostSessionLocal
    from app.db.models.user import User

    with HostSessionLocal() as db:
        return (
            db.query(User.id)
            .filter(
                User.tenant_id == tenant_id,
                User.market_user_id == market_user_id,
                User.is_active.is_(True),
            )
            .first()
            is not None
        )


def archive_from_crm_invoice(
    inv: dict[str, Any], *, market_user_id: int | None = None
) -> dict[str, Any]:
    """Archive one original CRM invoice without claiming that it was paid."""
    from app.domain.context.current_request import current_tenant_id

    tenant_id = current_tenant_id()
    if tenant_id is None:
        return {"archived": False, "reason_code": "tenant_context_required"}
    if type(inv.get("id")) is not int:
        return {"archived": False, "reason_code": "invoice_identity_required"}
    invoice_id = inv["id"]
    if invoice_id <= 0:
        return {"archived": False, "reason_code": "invoice_identity_required"}
    # The legacy display facade guesses whether "amount" means yuan or cents.
    # That heuristic is not an authoritative accounting source.
    amount_cents = inv.get("amount_cents")
    if type(amount_cents) is not int or amount_cents < 0:
        return {"archived": False, "reason_code": "invoice_amount_invalid"}
    entry = _ledger_item_from_invoice(inv)
    raw_date = str(inv.get("issued_at") or "")
    try:
        occurred_at = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
    except ValueError:
        return {"archived": False, "reason_code": "invoice_date_required"}
    if occurred_at.tzinfo is None:
        return {"archived": False, "reason_code": "invoice_timezone_required"}
    occurred_at = occurred_at.astimezone(UTC).replace(tzinfo=None)
    raw_uid = market_user_id if market_user_id is not None else inv.get("market_user_id")
    if raw_uid is not None and (type(raw_uid) is not int or raw_uid <= 0):
        return {"archived": False, "reason_code": "invoice_counterparty_invalid"}
    uid = raw_uid
    # The request may restrict the subject but must not replace a different
    # original CRM invoice counterparty when replaying an existing source ID.
    source_uid = inv.get("market_user_id")
    if market_user_id is not None and source_uid is not None and source_uid != market_user_id:
        return {"archived": False, "reason_code": "invoice_counterparty_conflict"}

    # A caller-supplied invoice dictionary is NOT an original business voucher.
    # Read the CRM source independently before creating any financial record.
    try:
        from app.domain.shared_services.user_cs_crm_store import get_crm_invoice_by_id

        original = get_crm_invoice_by_id(invoice_id)
    except RECOVERABLE_ERRORS:
        logger.warning("CRM original invoice cannot be read back", exc_info=True)
        return {"archived": False, "reason_code": "invoice_source_unavailable"}
    if not isinstance(original, dict):
        return {"archived": False, "reason_code": "invoice_source_missing"}
    authoritative = _ledger_item_from_invoice(original)
    incoming = _ledger_item_from_invoice(inv)
    identity_fields = (
        "source_id",
        "market_user_id",
        "invoice_no",
        "amount_cents",
        "currency",
        "status",
        "occurred_at",
        "label",
    )
    if any(authoritative.get(field) != incoming.get(field) for field in identity_fields):
        return {"archived": False, "reason_code": "invoice_source_conflict"}
    # A globally readable CRM invoice ID is not itself tenant authorization.
    # Only the live host identity mapping can justify a tenant's archive row.
    if type(uid) is not int or uid <= 0:
        return {"archived": False, "reason_code": "invoice_counterparty_invalid"}
    try:
        source_owned = _crm_market_user_owned(tenant_id, uid)
    except RECOVERABLE_ERRORS:
        logger.warning("CRM owner lookup failed; refusing archive", exc_info=True)
        return {"archived": False, "reason_code": "invoice_source_ownership_unavailable"}
    if not source_owned:
        return {"archived": False, "reason_code": "invoice_tenant_ownership_conflict"}

    amount = Decimal(amount_cents) / 100
    status = str(entry.get("status") or "issued")
    try:
        from sqlalchemy.exc import IntegrityError

        from app.db import SessionLocal
        from app.db.models.finance import FinancialTransaction

        def find_existing(db) -> dict[str, Any] | None:
            return _invoice_archive_existing(
                db,
                tenant_id,
                invoice_id,
                amount=amount,
                status=status,
                counterparty_id=uid,
                occurred_at=occurred_at,
                description=entry["label"],
            )

        try:
            with SessionLocal() as db:
                existing = find_existing(db)
                if existing is not None:
                    return existing
                txn = FinancialTransaction(
                    transaction_type="contract",
                    tenant_id=tenant_id,
                    currency="CNY",
                    amount=amount,
                    reference_type="crm_invoice",
                    reference_id=invoice_id,
                    description=entry["label"],
                    status=status,
                    counterparty_id=uid,
                    transaction_date=occurred_at,
                )
                db.add(txn)
                db.commit()
                db.refresh(txn)
                transaction_id = txn.id
            # Check in a fresh session. A successful commit alone is not an
            # independent persisted readback of the source voucher identity.
            with SessionLocal() as check_db:
                verified = find_existing(check_db)
            if (
                not verified
                or verified.get("archived") is not True
                or verified.get("transaction_id") != transaction_id
            ):
                return {
                    "archived": False,
                    "reason_code": "invoice_archive_readback_failed",
                }
            return {"archived": True, "transaction_id": transaction_id, "idempotent": False}
        except IntegrityError:
            # A concurrent writer may have committed the same business reference.
            # The unique key protects it; only an exact readback counts as success.
            with SessionLocal() as db:
                return find_existing(db) or {
                    "archived": False,
                    "reason_code": "invoice_archive_concurrent_conflict",
                }
    except RECOVERABLE_ERRORS:
        logger.warning("CRM invoice archive unavailable", exc_info=True)
        return {"archived": False, "reason_code": "invoice_archive_unavailable"}


def rebuild_ledger_archive(*, market_user_id: int | None = None) -> dict[str, Any]:
    """Rebuild only from an intact, duplicate-free paginated source listing.

    Collect and verify all pages before writing any archive rows. The source
    may still change between this read and the writes; callers must not treat
    a successful archive as bank settlement or a point-in-time audit snapshot.
    """
    from app.domain.context.current_request import TenantScopeError
    from app.domain.shared_services.user_cs_crm_store import list_crm_invoices

    page_size = 500
    max_source_rows = 100_000
    offset = 0
    total: int | None = None
    rows: list[dict[str, Any]] = []
    source_ids: set[int] = set()
    pages_read = 0

    def incomplete(reason: str) -> dict[str, Any]:
        return {
            "rebuilt": 0,
            "rejected": 0,
            "complete": False,
            "reason_code": reason,
            "market_user_id": market_user_id,
            "source_total": total,
            "pages_read": pages_read,
        }

    try:
        tenant_id = _ledger_tenant_id()
    except TenantScopeError:
        return incomplete("tenant_context_required")
    market_user_ids = _ledger_market_accounts(tenant_id, market_user_id)
    if market_user_id is not None and not market_user_ids:
        return incomplete("invoice_tenant_ownership_conflict")

    while total is None or offset < total:
        data = list_crm_invoices(
            market_user_id=market_user_id,
            market_user_ids=market_user_ids,
            limit=page_size,
            offset=offset,
        )
        page_rows = data.get("items") if isinstance(data, dict) else None
        page_total = data.get("total") if isinstance(data, dict) else None
        if not isinstance(page_rows, list) or type(page_total) is not int or page_total < 0:
            return incomplete("invoice_source_unavailable")
        if total is None:
            total = page_total
        if page_total != total:
            return incomplete("invoice_source_changed_during_pagination")
        if total > max_source_rows:
            return incomplete("invoice_source_exceeds_rebuild_limit")
        if "offset" in data and data["offset"] != offset:
            return incomplete("invoice_source_wrong_page")
        expected = min(page_size, total - offset)
        if len(page_rows) != expected:
            return incomplete("invoice_source_truncated")
        for inv in page_rows:
            if not isinstance(inv, dict) or type(inv.get("id")) is not int or inv["id"] <= 0:
                return incomplete("invoice_source_invalid_row")
            if (
                type(inv.get("market_user_id")) is not int
                or inv["market_user_id"] not in market_user_ids
            ):
                return incomplete("invoice_source_scope_conflict")
            if inv["id"] in source_ids:
                return incomplete("invoice_source_duplicate")
            source_ids.add(inv["id"])
            rows.append(inv)
        pages_read += 1
        offset += len(page_rows)

    # Offset pagination is not a transactional snapshot: the underlying
    # CRM SQLite store may change between SELECTs. Confirm the entire ordered
    # source twice before any financial archive write; a mismatch is UNKNOWN,
    # not a successful partial rebuild.
    verify_offset = 0
    while verify_offset < len(rows):
        data = list_crm_invoices(
            market_user_id=market_user_id,
            market_user_ids=market_user_ids,
            limit=page_size,
            offset=verify_offset,
        )
        page_rows = data.get("items") if isinstance(data, dict) else None
        page_total = data.get("total") if isinstance(data, dict) else None
        expected_rows = rows[verify_offset : verify_offset + page_size]
        if (
            type(page_total) is not int
            or page_total != total
            or not isinstance(page_rows, list)
            or page_rows != expected_rows
            or ("offset" in data and data["offset"] != verify_offset)
        ):
            return incomplete("invoice_source_changed_during_pagination")
        verify_offset += len(expected_rows)

    if _ledger_market_accounts(tenant_id, market_user_id) != market_user_ids:
        return incomplete("invoice_source_scope_changed")

    rebuilt = rejected = already_archived = 0
    for inv in rows:
        outcome = archive_from_crm_invoice(inv, market_user_id=market_user_id)
        if outcome.get("archived") is True:
            rebuilt += 1
            already_archived += outcome.get("idempotent") is True
        else:
            rejected += 1
    scope_changed = _ledger_market_accounts(tenant_id, market_user_id) != market_user_ids
    return {
        "rebuilt": rebuilt,
        "rejected": rejected,
        "already_archived": already_archived,
        "complete": rejected == 0 and not scope_changed,
        "reason_code": (
            "invoice_source_scope_changed"
            if scope_changed
            else "invoice_archive_rejected" if rejected else None
        ),
        "market_user_id": market_user_id,
        "source_total": total,
        "pages_read": pages_read,
    }
