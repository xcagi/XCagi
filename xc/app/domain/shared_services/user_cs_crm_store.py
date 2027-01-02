"""内部客服 CRM 视图聚合（本地 pipeline 字段 · 远端同步留待 MODstore）。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from app.domain.shared_services.user_cs_pipeline import _pipeline_roots, load_pipeline


class CrmSyncError(Exception):
    def __init__(self, message: str, *, details: str = "") -> None:
        super().__init__(message)
        self.details = details


def get_crm_bundle_for_market_user(market_user_id: int) -> dict[str, Any]:
    from app.domain.shared_services.user_cs_pipeline import load_pipeline

    doc = load_pipeline(int(market_user_id))
    opp_id = int(doc.get("crm_opportunity_id") or 0)
    quote_id = int(doc.get("crm_quote_id") or 0)
    invoice_id = int(doc.get("crm_invoice_id") or 0)
    quote_draft = doc.get("quote_draft") if isinstance(doc.get("quote_draft"), dict) else None
    delivery = doc.get("delivery") if isinstance(doc.get("delivery"), dict) else None

    opportunity = None
    if opp_id > 0 or doc.get("landing_contact_id") or doc.get("erp_customer_name"):
        opportunity = {
            "id": opp_id or None,
            "landing_contact_id": int(doc.get("landing_contact_id") or 0) or None,
            "company": str(doc.get("erp_customer_name") or ""),
        }

    quote = None
    if quote_id > 0 or quote_draft:
        quote = {
            "id": quote_id or None,
            "status": str((quote_draft or {}).get("status") or doc.get("stage") or ""),
            "summary": str((quote_draft or {}).get("summary") or ""),
        }

    invoice = None
    if invoice_id > 0:
        invoice = {"id": invoice_id, "invoice_no": str(doc.get("invoice_no") or "")}

    return {
        "opportunity": opportunity,
        "quote": quote,
        "invoice": invoice,
        "delivery": delivery,
        "synced_at": str(doc.get("crm_db_synced_at") or doc.get("crm_funnel_synced_at") or ""),
    }


def sync_crm_from_pipeline_doc(doc: dict[str, Any]) -> dict[str, Any]:
    doc = dict(doc)
    doc["crm_funnel_synced_at"] = (
        doc.get("crm_funnel_synced_at") or doc.get("updated_at") or datetime.now(UTC).isoformat()
    )
    return doc


def _external_crm_unavailable(market_user_id: int) -> NoReturn:
    if int(market_user_id) <= 0:
        raise ValueError("market_user_id 无效")
    raise CrmSyncError("未配置外部 CRM 同步服务")


async def push_external_crm_for_market_user(
    market_user_id: int, *, username: str = ""
) -> dict[str, Any]:
    _external_crm_unavailable(market_user_id)


async def pull_external_crm_for_market_user(
    market_user_id: int, *, username: str = ""
) -> dict[str, Any]:
    _external_crm_unavailable(market_user_id)


def _crm_db_path() -> Path:
    root = _pipeline_roots()[0].parent / "user_cs_crm"
    root.mkdir(parents=True, exist_ok=True)
    return root / "crm.db"


@contextmanager
def _connect():
    ensure_crm_schema()
    conn = sqlite3.connect(str(_crm_db_path()))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def ensure_crm_schema() -> None:
    with sqlite3.connect(str(_crm_db_path())) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cs_crm_intakes "
            "(landing_contact_id INTEGER PRIMARY KEY, payload_sha256 TEXT NOT NULL)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cs_crm_opportunities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_user_id INTEGER NOT NULL,
                company TEXT,
                status TEXT DEFAULT 'open',
                payload_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cs_crm_invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_user_id INTEGER NOT NULL,
                opportunity_id INTEGER,
                invoice_no TEXT NOT NULL,
                amount_cents INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'issued',
                payment_reference TEXT,
                payload_json TEXT,
                issued_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def get_opportunity_by_market_user(market_user_id: int) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM cs_crm_opportunities WHERE market_user_id = ? ORDER BY id DESC LIMIT 1",
            (int(market_user_id),),
        ).fetchone()
    return dict(row) if row else None


def _ensure_opportunity(market_user_id: int, *, username: str = "", doc=None) -> dict[str, Any]:
    if doc is None:
        doc = load_pipeline(int(market_user_id), username=username)
    now = _now_iso()
    company = str(doc.get("erp_customer_name") or doc.get("username") or "")
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM cs_crm_opportunities WHERE market_user_id = ? ORDER BY id DESC LIMIT 1",
            (market_user_id,),
        ).fetchone()
        if existing:
            return dict(existing)
        cur = conn.execute(
            """
            INSERT INTO cs_crm_opportunities
            (market_user_id, company, status, payload_json, created_at, updated_at)
            VALUES (?, ?, 'open', ?, ?, ?)
            """,
            (int(market_user_id), company, json.dumps({"username": username}), now, now),
        )
        oid = int(cur.lastrowid)
    return {"id": oid, "market_user_id": int(market_user_id), "company": company, "status": "open"}


def create_crm_invoice_for_pipeline(
    market_user_id: int,
    *,
    opportunity_id: int | None = None,
    amount_cents: int = 0,
    payment_reference: str = "",
    username: str = "",
) -> dict[str, Any]:
    _ = username
    uid = int(market_user_id)
    if uid <= 0:
        raise ValueError("market_user_id 无效")
    # Explicit opportunity IDs must never create a replacement customer record.
    oid = int(opportunity_id or 0)
    if not oid:
        oid = int(_ensure_opportunity(uid).get("id") or 0)
    now = _now_iso()
    invoice_no = f"INV-{int(market_user_id)}-{uuid.uuid4().hex[:8].upper()}"
    with _connect() as conn:
        if payment_reference:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                "SELECT * FROM cs_crm_invoices WHERE payment_reference=?", (payment_reference,)
            ).fetchone()
            if old:
                if (old["market_user_id"], old["opportunity_id"], old["amount_cents"], old["status"]) != (
                    uid, oid, amount_cents, "issued"
                ):
                    raise ValueError("原付款与发票不符")
                return {k: old[k] for k in (
                    "id", "market_user_id", "opportunity_id", "amount_cents", "status",
                    "invoice_no", "issued_at", "payment_reference",
                )} | {"label": old["invoice_no"]}
        cur = conn.execute(
            """
            INSERT INTO cs_crm_invoices
            (market_user_id, opportunity_id, invoice_no, amount_cents, status, issued_at, created_at, payment_reference)
            SELECT market_user_id, id, ?, ?, 'issued', ?, ?, ?
            FROM cs_crm_opportunities WHERE id = ? AND market_user_id = ?
            """,
            (invoice_no, int(amount_cents), now, now, payment_reference, oid, uid),
        )
        if cur.rowcount != 1:
            raise ValueError("商机不存在或与客户不匹配")
        iid = int(cur.lastrowid)
    return {
        "id": iid,
        "market_user_id": int(market_user_id),
        "opportunity_id": oid,
        "invoice_no": invoice_no,
        "amount_cents": int(amount_cents),
        "status": "issued",
        "issued_at": now,
        "label": invoice_no,
        "payment_reference": payment_reference,
    }


def list_crm_invoices(
    *,
    market_user_id: int | None = None,
    market_user_ids: set[int] | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if market_user_id:
        clauses.append("market_user_id = ?")
        params.append(int(market_user_id))
    # None preserves existing callers; an explicit empty set must never read all accounts.
    if market_user_ids is not None:
        clauses.append("market_user_id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(market_user_ids)))
    if status:
        clauses.append("status = ?")
        params.append(str(status).strip())
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with _connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM cs_crm_invoices " + where,
            params,
        ).fetchone()["c"]
        rows = conn.execute(
            "SELECT * FROM cs_crm_invoices " + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, int(limit), int(offset)],
        ).fetchall()
    items = [dict(r) for r in rows]
    return {"items": items, "total": int(total), "limit": int(limit), "offset": int(offset)}


def list_invoices_for_users(market_user_ids: set[int], *, limit: int) -> list[dict[str, Any]]:
    """Read the newest invoices within the complete set of host-authorized accounts."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM cs_crm_invoices "
            "WHERE market_user_id IN (SELECT value FROM json_each(?)) ORDER BY id DESC LIMIT ?",
            (json.dumps(sorted(market_user_ids)), limit),
        ).fetchall()
    return [dict(row) for row in rows]


def summarize_invoices_for_users(market_user_ids: set[int]) -> tuple[int, int]:
    """Count and sum the complete owned invoice set in one SQLite snapshot."""
    with _connect() as conn:
        count, cents, invalid = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0), "
            "COUNT(CASE WHEN typeof(amount_cents) != 'integer' THEN 1 END) FROM cs_crm_invoices "
            "WHERE market_user_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(market_user_ids)),),
        ).fetchone()
    if invalid:
        raise ValueError("CRM 发票金额必须是整数分")
    return int(count), int(cents)


def get_crm_invoice_by_id(invoice_id: int) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM cs_crm_invoices WHERE id = ?",
            (int(invoice_id),),
        ).fetchone()
    return dict(row) if row else None


__all__ = [
    "CrmSyncError",
    "_connect",
    "create_crm_invoice_for_pipeline",
    "ensure_crm_schema",
    "get_crm_bundle_for_market_user",
    "get_crm_invoice_by_id",
    "get_opportunity_by_market_user",
    "list_crm_invoices",
    "pull_external_crm_for_market_user",
    "push_external_crm_for_market_user",
    "sync_crm_from_pipeline_doc",
]
