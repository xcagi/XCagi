"""Monthly targets and submitted forecasts. The CRM workspace owns the opportunity."""

import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.mod_sdk.crm_workspace import CrmCore, CrmError, actor_access, crm_session
from app.mod_sdk.host_services import resolve_session_user
from app.mod_sdk.owner_workspace import owner_workspace

MOD_ID = "xcagi-crm-sales-planning"
Month = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")]


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version: int = Field(ge=0, le=2**31 - 1)
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2, allow_inf_nan=False)
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


@contextmanager
def ledger(tenant, *, write=False):
    workspace = owner_workspace(MOD_ID, owner_id=f"tenant:{tenant}")
    workspace.root.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(workspace.file_path("sales-planning.sqlite3"), timeout=10)) as db,
        db,
    ):
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS submissions (
            month TEXT NOT NULL, opportunity_id INTEGER NOT NULL, version INTEGER NOT NULL,
            amount_cents INTEGER NOT NULL, note TEXT NOT NULL, name TEXT NOT NULL,
            entered_by INTEGER NOT NULL, entered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (month, opportunity_id, version))""")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def submitting_user_id(request):
    user = resolve_session_user(request)
    if user is None or type(user.id) is not int or user.id < 1:
        raise HTTPException(401, "请重新登录后提交销售计划")
    return user.id


def money(cents):
    return format(Decimal(cents).scaleb(-2), ".2f")


def view(row):
    if row is None:
        return None
    result = dict(row)
    result["amount"] = money(result.pop("amount_cents"))
    return result


def record(db, month, oid, name, actor, body):
    latest = db.execute(
        "SELECT * FROM submissions WHERE month=? AND opportunity_id=? ORDER BY version DESC LIMIT 1",
        (month, oid),
    ).fetchone()
    current = latest["version"] if latest else 0
    cents = int(body.amount * 100)
    if body.base_version != current:
        replay = db.execute(
            "SELECT * FROM submissions WHERE month=? AND opportunity_id=? AND version=?",
            (month, oid, body.base_version + 1),
        ).fetchone()
        if replay and (replay["entered_by"], replay["amount_cents"], replay["note"]) == (
            actor,
            cents,
            body.note,
        ):
            return view(replay)
        raise HTTPException(409, "版本已更新，请重新读取后提交")
    db.execute(
        "INSERT INTO submissions(month,opportunity_id,version,amount_cents,note,name,entered_by) VALUES(?,?,?,?,?,?,?)",
        (month, oid, current + 1, cents, body.note, name, actor),
    )
    return view(db.execute("SELECT * FROM submissions WHERE rowid=last_insert_rowid()").fetchone())


def register_fastapi_routes(app, mod_id):
    if mod_id != MOD_ID:
        raise ValueError("销售预测包标识不匹配")
    router = APIRouter(prefix=f"/api/mod/{MOD_ID}")

    @router.get("/opportunities")
    def opportunities(
        request: Request, q: str = Query("", max_length=200), page: int = Query(1, ge=1, le=10**7)
    ):
        tenant, _ = actor_access(request, "customer.view", addon=MOD_ID)
        with crm_session(tenant) as db:
            return CrmCore(db, tenant).list_records("opportunities", page=page, per_page=30, q=q)

    @router.get("/months/{month}")
    def monthly(month: Month, request: Request, page: int = Query(1, ge=1, le=10**7)):
        tenant, codes = actor_access(request, "customer.view", addon=MOD_ID)
        with ledger(tenant) as db:
            target = db.execute(
                "SELECT * FROM submissions WHERE month=? AND opportunity_id=0 ORDER BY version DESC LIMIT 1",
                (month,),
            ).fetchone()
            # Only the latest entry for each opportunity contributes to this month.
            latest = """ FROM submissions s JOIN (
                SELECT opportunity_id, MAX(version) AS version FROM submissions
                WHERE month=? AND opportunity_id>0 GROUP BY opportunity_id
            ) l ON l.opportunity_id=s.opportunity_id AND l.version=s.version WHERE s.month=?"""
            params = (month, month)
            total = db.execute("SELECT COUNT(*)" + latest, params).fetchone()[0]
            # Sum in Python to preserve cents beyond SQLite's signed 64-bit SUM range.
            projected = sum(r[0] for r in db.execute("SELECT amount_cents" + latest, params))
            rows = db.execute(
                "SELECT s.*" + latest + " ORDER BY s.opportunity_id LIMIT 30 OFFSET ?",
                (*params, (page - 1) * 30),
            )
            return {
                "target": view(target),
                "currency": "CNY",
                "forecast": money(projected),
                "gap": money(target["amount_cents"] - projected) if target else None,
                "records": [view(row) for row in rows],
                "total": total,
                "page": page,
                "can_edit": "customer.edit" in codes,
            }

    @router.get("/months/{month}/history/{oid}")
    def history(
        month: Month,
        oid: Annotated[int, Field(ge=0, lt=2**63)],
        request: Request,
        page: int = Query(1, ge=1, le=10**7),
    ):
        tenant, _ = actor_access(request, "customer.view", addon=MOD_ID)
        with ledger(tenant) as db:
            rows = db.execute(
                "SELECT * FROM submissions WHERE month=? AND opportunity_id=? "
                "ORDER BY version DESC LIMIT 30 OFFSET ?",
                (month, oid, (page - 1) * 30),
            )
            return {"records": [view(row) for row in rows]}

    @router.post("/months/{month}/target")
    def set_target(month: Month, body: Submission, request: Request):
        tenant, _ = actor_access(request, "customer.view", "customer.edit", addon=MOD_ID)
        actor = submitting_user_id(request)
        with ledger(tenant, write=True) as db:
            return record(db, month, 0, "月度销售目标", actor, body)

    @router.post("/months/{month}/opportunities/{oid}")
    def forecast(
        month: Month, oid: Annotated[int, Field(gt=0, lt=2**63)], body: Submission, request: Request
    ):
        tenant, _ = actor_access(request, "customer.view", "customer.edit", addon=MOD_ID)
        actor = submitting_user_id(request)
        try:
            with crm_session(tenant) as db:
                opportunity = CrmCore(db, tenant).get_record("opportunities", oid)
        except CrmError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        with ledger(tenant, write=True) as db:
            if not db.execute(
                "SELECT 1 FROM submissions WHERE month=? AND opportunity_id=0", (month,)
            ).fetchone():
                raise HTTPException(409, "请先登记该月销售目标")
            return record(db, month, oid, opportunity["name"], actor, body)

    app.include_router(router)


def mod_init():
    """The package creates its journal only for authorized tenants."""
