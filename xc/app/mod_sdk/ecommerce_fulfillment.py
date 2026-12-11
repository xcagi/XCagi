"""Read-only ecommerce fulfillment reconciliation over the existing handover ledger."""
from pathlib import Path
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods.mod_auth import get_mod_context
from app.mod_sdk.industry_handover import display, transaction
from app.mod_sdk.owner_workspace import owner_workspace

MOD_ID = "ecommerce-retail-industry"
_PAGE = 50
_QUANTITIES = ("expected", "accepted", "rejected", "outstanding")


def read_review(conn: sqlite3.Connection, source_ref: str, after: int,
                pending_after: str = "") -> dict:
    where = " WHERE d.source_ref=?" if source_ref else ""
    args = (source_ref,) if source_ref else ()
    totals = {}
    pending = []
    # Aggregate each dispatch first: joining receipts must not multiply expected quantity.
    rows = conn.execute(
        "SELECT d.code,d.source_ref,d.subject,d.receiver,d.created_at,d.unit,d.expected,"
        "COALESCE(SUM(r.accepted),0) AS accepted,"
        "COALESCE(SUM(r.rejected),0) AS rejected,"
        "COUNT(CASE WHEN r.rejected>0 AND s.receipt IS NULL THEN 1 END) AS unresolved "
        "FROM dispatch d LEFT JOIN receipt r ON r.dispatch=d.code "
        "LEFT JOIN discrepancy_resolution s ON s.dispatch=r.dispatch AND s.receipt=r.code"
        + where + " GROUP BY d.code ORDER BY d.code", args,
    )
    for row in rows:
        group = totals.setdefault(row["unit"], {"unit": row["unit"], "dispatches": 0,
            "pending_dispatches": 0, "unresolved_receipts": 0, **dict.fromkeys(_QUANTITIES, 0)})
        remaining = row["expected"] - row["accepted"] - row["rejected"]
        group["dispatches"] += 1
        group["pending_dispatches"] += int(remaining > 0)
        group["unresolved_receipts"] += row["unresolved"]
        for key in ("expected", "accepted", "rejected"):
            group[key] += row[key]
        group["outstanding"] += remaining
        if remaining > 0 and row["code"] > pending_after and len(pending) <= _PAGE:
            pending.append({
                "dispatch_code": row["code"], "source_ref": row["source_ref"],
                "subject": row["subject"], "receiver": row["receiver"],
                "created_at": row["created_at"], "unit": row["unit"],
                "expected": display(row["expected"]), "accepted": display(row["accepted"]),
                "rejected": display(row["rejected"]), "outstanding": display(remaining),
            })
    for group in totals.values():
        for key in _QUANTITIES:
            group[key] = display(group[key])
    queue = conn.execute(
        "SELECT r.rowid AS cursor,d.code AS dispatch_code,d.source_ref,d.unit,"
        "r.code AS receipt_code,r.evidence,r.rejected,r.reason,r.recorded_at "
        "FROM receipt r JOIN dispatch d ON d.code=r.dispatch "
        "LEFT JOIN discrepancy_resolution s ON s.dispatch=r.dispatch AND s.receipt=r.code "
        "WHERE r.rejected>0 AND s.receipt IS NULL AND r.rowid>?"
        + (" AND d.source_ref=?" if source_ref else "") + " ORDER BY r.rowid LIMIT ?",
        (after, *args, _PAGE + 1),
    ).fetchall()
    records = []
    for row in queue[:_PAGE]:
        record = dict(row)
        record.pop("cursor")
        record["rejected"] = display(record["rejected"])
        records.append(record)
    return {"unit_totals": sorted(totals.values(), key=lambda row: row["unit"]),
            "pending_dispatches": pending[:_PAGE],
            "next_pending_after": pending[_PAGE - 1]["dispatch_code"] if len(pending) > _PAGE else None,
            "unresolved": records,
            "next_after": queue[_PAGE - 1]["cursor"] if len(queue) > _PAGE else None}


def register_ecommerce_fulfillment(app, mod_id: str) -> None:
    if mod_id != MOD_ID:
        raise ValueError("ecommerce fulfillment identity mismatch")
    router = APIRouter(prefix=f"/api/mod/{mod_id}/fulfillment-review", tags=[mod_id])

    def storage(request: Request) -> Path:
        if get_mod_context(request).mod_id != mod_id:
            raise HTTPException(403, "扩展上下文不匹配")
        scope = enterprise_intelligence_scope(get_logged_in_user(request))
        if not scope or not scope[1]:
            raise HTTPException(403, "须由企业主账号办理")
        return owner_workspace(mod_id, owner_id=scope[0]).file_path("handovers.db")

    @router.get("")
    def review(source_ref: str = Query("", max_length=200), after: int = Query(0, ge=0, le=2**63-1),
               pending_after: str = Query("", max_length=64, pattern=r"^(?:[A-Za-z0-9_-]{1,64})?$"),
               path: Path = Depends(storage)):
        with transaction(path) as conn:
            return read_review(conn, source_ref.strip(), after, pending_after)

    app.include_router(router)
