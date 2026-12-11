"""Owner-scoped quantity handovers with partial receipts and an immutable evidence trail."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods.mod_auth import get_mod_context
from app.mod_sdk.owner_workspace import owner_workspace

Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Quantity = Annotated[str, StringConstraints(pattern=r"^(0|[1-9][0-9]{0,9})(\.[0-9]{1,3})?$")]


class Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Code
    subject: Label
    source_ref: Label
    receiver: Label
    expected: Quantity
    unit: Label


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Code
    evidence: Label
    accepted: Quantity
    rejected: Quantity
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] = ""
    revision: int = Field(strict=True, ge=1)


class DiscrepancyResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["replacement_received", "return_confirmed", "variance_agreed"]
    evidence: Label
    note: Label


def units(value: str) -> int:
    return int(Decimal(value) * 1000)


def display(value: int) -> str:
    return format(Decimal(value) / 1000, "f")


@contextmanager
def transaction(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""CREATE TABLE IF NOT EXISTS dispatch(
            code TEXT PRIMARY KEY, subject TEXT NOT NULL, source_ref TEXT NOT NULL,
            receiver TEXT NOT NULL, expected INTEGER NOT NULL, unit TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS receipt(
            dispatch TEXT NOT NULL REFERENCES dispatch(code), code TEXT NOT NULL,
            evidence TEXT NOT NULL, accepted INTEGER NOT NULL, rejected INTEGER NOT NULL,
            reason TEXT NOT NULL, recorded_at TEXT DEFAULT CURRENT_TIMESTAMP NOT NULL,
            PRIMARY KEY(dispatch,code), UNIQUE(dispatch,evidence))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS discrepancy_resolution(
            dispatch TEXT NOT NULL, receipt TEXT NOT NULL, outcome TEXT NOT NULL,
            evidence TEXT NOT NULL, note TEXT NOT NULL,
            recorded_at TEXT DEFAULT CURRENT_TIMESTAMP NOT NULL,
            PRIMARY KEY(dispatch,receipt), UNIQUE(dispatch,evidence),
            FOREIGN KEY(dispatch,receipt) REFERENCES receipt(dispatch,code))""")
        yield conn


_SUMMARY = """SELECT d.*, COALESCE(SUM(r.accepted),0) AS accepted,
              COALESCE(SUM(r.rejected),0) AS rejected, COUNT(r.code)+1 AS revision,
              COUNT(CASE WHEN r.rejected>0 AND s.receipt IS NULL THEN 1 END) AS unresolved_receipts
              FROM dispatch AS d LEFT JOIN receipt AS r ON r.dispatch=d.code
              LEFT JOIN discrepancy_resolution AS s ON s.dispatch=r.dispatch AND s.receipt=r.code"""


def summary(row: sqlite3.Row) -> dict:
    result = dict(row)
    outstanding = row["expected"] - row["accepted"] - row["rejected"]
    result["outstanding"] = display(outstanding)
    result["status"] = ("open" if row["revision"] == 1 else "partial") if outstanding else (
        "closed_with_discrepancy" if row["rejected"] else "accepted"
    )
    for key in ("expected", "accepted", "rejected"):
        result[key] = display(row[key])
    return result


def lookup(conn: sqlite3.Connection, code: str) -> dict:
    row = conn.execute(_SUMMARY + " WHERE d.code=? GROUP BY d.code", (code,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到交接单")
    return summary(row)



_SERIAL_PREFIX = "SN1|"
_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _serial_fields(reason: str) -> tuple[str, str]:
    parts = reason.split("|")
    if (len(parts) != 4 or parts[0] != "SN1" or not _SERIAL_RE.fullmatch(parts[1])
            or parts[2] not in {"P", "F"} or len(parts[3]) > 120
            or any(c in parts[3] for c in "\r\n") or parts[3] != parts[3].strip()
            or (parts[2] == "F" and not parts[3])):
        raise HTTPException(422, "序列号测试回执格式或失败说明无效")
    return parts[1], parts[2]


def _validate_electronics_serial(conn, current: dict, body: Receipt, accepted: int, rejected: int):
    """Only the explicitly tagged electronics receipt uses per-unit rules."""
    if not body.reason.startswith(_SERIAL_PREFIX):
        return
    serial, outcome = _serial_fields(body.reason)
    if ((accepted, rejected) != ((1000, 0) if outcome == "P" else (0, 1000))
            or any(units(current[k]) % 1000 for k in ("expected", "accepted", "rejected", "outstanding"))):
        raise HTTPException(422, "序列号回执须对应整块或整台的一件测试结果")
    # Same owner workspace and dispatch, under the existing BEGIN IMMEDIATE transaction.
    for row in conn.execute(
        "SELECT reason FROM receipt WHERE dispatch=? AND substr(reason,1,4)=?",
        (current["code"], _SERIAL_PREFIX),
    ):
        try:
            prior_serial, _ = _serial_fields(row["reason"])
        except HTTPException as exc:
            raise HTTPException(409, "已有序列号回执格式异常，请先核对原凭证") from exc
        if prior_serial == serial:
            raise HTTPException(409, "本送检单已登记该序列号，请办理原差异处置而非重复点收")



def _validate_automotive_label(current: dict, body: Receipt, accepted: int, rejected: int):
    """Validate explicitly tagged line-side receipts against the original dispatch."""
    if not body.reason.startswith("LS1|"):
        return
    try:
        fields = json.loads(body.reason[4:])
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "线边标签回执格式无效") from exc
    if not isinstance(fields, list) or len(fields) != 2:
        raise HTTPException(422, "线边标签回执格式无效")
    actual, note = fields
    if (not isinstance(actual, str) or not actual or len(actual) > 160 or actual != actual.strip()
            or not isinstance(note, str) or len(note) > 80 or note != note.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in actual + note)
            or (rejected and not note) or (actual != current["subject"] and accepted)):
        raise HTTPException(422, "标签不符不得记合格，差异须有原因")
    if (current["unit"] not in {"件", "箱"} or accepted % 1000 or rejected % 1000
            or any(units(current[k]) % 1000 for k in ("expected", "accepted", "rejected", "outstanding"))):
        raise HTTPException(422, "线边点收数量须为整数件或箱")


def _validate_textile_cut(current: dict, body: Receipt, accepted: int, rejected: int):
    """Validate tagged cut-piece counts inside the original receipt transaction."""
    if not body.reason.startswith("TX1|"):
        return
    try:
        fields = json.loads(body.reason[4:])
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "裁片分项回执格式无效") from exc
    if not isinstance(fields, list) or len(fields) != 4:
        raise HTTPException(422, "裁片分项回执格式无效")
    actual, damage, stain, cut = fields
    if (not isinstance(actual, str) or not actual or len(actual) > 200
            or actual != actual.strip() or any(ord(c) < 32 or ord(c) == 127 for c in actual)
            or any(type(n) is not int or not 0 <= n <= 9999999999
                   for n in (damage, stain, cut))):
        raise HTTPException(422, "裁片标签或分项数量无效")
    if (current["unit"] not in {"件", "包"} or accepted % 1000 or rejected % 1000
            or any(units(current[k]) % 1000 for k in ("expected", "accepted", "rejected", "outstanding"))):
        raise HTTPException(422, "裁片点收须为整数件或包")
    defects = (damage + stain + cut) * 1000
    if (actual != current["subject"] and (accepted or defects)
            or actual == current["subject"] and defects != rejected):
        raise HTTPException(422, "错款不得记合格，质量差异分类须与差异量一致")


def _validate_medical_receipt(current: dict, body: Receipt, accepted: int, rejected: int):
    """Physical receipt only; document identifiers do not prove quality release."""
    if not accepted:
        return
    if not body.reason.startswith("MD1|"):
        raise HTTPException(422, "药械正向点收须登记原单标签、效期与质量追溯资料编号")
    try:
        fields = json.loads(body.reason[4:])
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "药械点收资料格式无效") from exc
    if not isinstance(fields, list) or len(fields) != 6:
        raise HTTPException(422, "药械点收资料格式无效")
    label, expiry, quality, review, trace, note = fields
    if any(not isinstance(v, str) or v != v.strip()
           or any(ord(c) < 32 or ord(c) == 127 for c in v) for v in fields):
        raise HTTPException(422, "药械点收资料格式无效")
    if label != current["subject"] or not all((quality, review, trace)) or (rejected and not note):
        raise HTTPException(422, "标签不符、资料缺项或差异无说明，不得登记正向点收")
    try:
        expires = date.fromisoformat(expiry)
    except ValueError as exc:
        raise HTTPException(422, "药械效期须为有效日期") from exc
    if expires.isoformat() != expiry or expires <= date.today():
        raise HTTPException(422, "效期已到或格式无效，不得登记正向点收")


def _packaging_count(mod_id: str, unit: str) -> bool:
    return mod_id == "accessories-packaging-industry" or (mod_id == "coating-industry" and unit == "桶")


def _wholesale_source_totals(conn: sqlite3.Connection, source_ref: str, receiver: str) -> list[dict]:
    clauses = ["d.source_ref=?"]
    params = [source_ref]
    if receiver:
        clauses.append("d.receiver=?")
        params.append(receiver)
    totals: dict[str, dict] = {}
    for row in conn.execute(_SUMMARY + " WHERE " + " AND ".join(clauses) + " GROUP BY d.code", params):
        unit = row["unit"]
        total = totals.setdefault(unit, {"unit": unit, "dispatch_count": 0, "expected": 0,
                                         "accepted": 0, "rejected": 0, "unresolved_receipts": 0})
        total["dispatch_count"] += 1
        for key in ("expected", "accepted", "rejected", "unresolved_receipts"):
            total[key] += row[key]
    for total in totals.values():
        total["outstanding"] = total["expected"] - total["accepted"] - total["rejected"]
        for key in ("expected", "accepted", "rejected", "outstanding"):
            total[key] = display(total[key])
    return [totals[unit] for unit in sorted(totals)]


def register_handover(app, mod_id: str, manifest_path: Path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["id"] != mod_id:
        raise ValueError("industry handover identity mismatch")
    settings = manifest["quantity_handover"]
    router = APIRouter(prefix=f"/api/mod/{mod_id}/handovers", tags=[mod_id])

    def storage(request: Request) -> Path:
        if get_mod_context(request).mod_id != mod_id:
            raise HTTPException(403, "扩展上下文不匹配")
        scope = enterprise_intelligence_scope(get_logged_in_user(request))
        if not scope or not scope[1]:
            raise HTTPException(403, "须由企业主账号办理")
        return owner_workspace(mod_id, owner_id=scope[0]).file_path("handovers.db")

    @router.get("")
    def listing(after: str = Query("", max_length=64),
                source_ref: str = Query("", max_length=200),
                receiver: str = Query("", max_length=200),
                path: Path = Depends(storage)):
        clauses = ["d.code>?"]
        params = [after]
        if source_ref:
            clauses.append("d.source_ref=?")
            params.append(source_ref)
        if receiver:
            clauses.append("d.receiver=?")
            params.append(receiver)
        with transaction(path) as conn:
            rows = conn.execute(_SUMMARY + " WHERE " + " AND ".join(clauses)
                                + " GROUP BY d.code ORDER BY d.code LIMIT 51",
                                params).fetchall()
            totals = (_wholesale_source_totals(conn, source_ref, receiver)
                      if mod_id == "wholesale-distribution-industry" and source_ref else None)
        result = {"workflow": settings, "records": [summary(r) for r in rows[:50]],
                  "next_after": rows[49]["code"] if len(rows) > 50 else None}
        if totals is not None:
            result["source_totals"] = totals
        return result

    @router.post("", status_code=201)
    def create(body: Dispatch, path: Path = Depends(storage)):
        expected = units(body.expected)
        if not expected or body.unit not in settings["units"]:
            raise HTTPException(422, "请填写正数及本业务支持的单位")
        values = (body.code, body.subject, body.source_ref, body.receiver, expected, body.unit)
        with transaction(path) as conn:
            prior = conn.execute("SELECT code,subject,source_ref,receiver,expected,unit FROM dispatch WHERE code=?",
                                 (body.code,)).fetchone()
            if prior and tuple(prior) != values:
                raise HTTPException(409, "交接单号已用于另一笔业务")
            if not prior:
                if mod_id == "automotive-sales-service-industry" and expected % 1000:
                    raise HTTPException(422, "车辆应交量须为整数辆")
                if _packaging_count(mod_id, body.unit) and expected % 1000:
                    raise HTTPException(422, f"包装应交量须为整数{body.unit}")
                conn.execute("INSERT INTO dispatch(code,subject,source_ref,receiver,expected,unit) VALUES(?,?,?,?,?,?)",
                             values)
            return lookup(conn, body.code)

    @router.get("/{code}")
    def detail(code: Code, path: Path = Depends(storage)):
        with transaction(path) as conn:
            row = lookup(conn, code)
            receipts = [dict(r) for r in conn.execute(
                "SELECT code,evidence,accepted,rejected,reason,recorded_at FROM receipt WHERE dispatch=? ORDER BY rowid",
                (code,))]
            resolutions = {r["receipt"]: dict(r) for r in conn.execute(
                "SELECT receipt,outcome,evidence,note,recorded_at FROM discrepancy_resolution "
                "WHERE dispatch=?", (code,))}
            for receipt in receipts:
                receipt["resolution"] = resolutions.get(receipt["code"])
                for key in ("accepted", "rejected"):
                    receipt[key] = display(receipt[key])
            return {**row, "receipts": receipts}

    @router.post("/{code}/receipts", status_code=201)
    def receive(code: Code, body: Receipt, path: Path = Depends(storage)):
        accepted, rejected = units(body.accepted), units(body.rejected)
        if not accepted + rejected or (rejected and not body.reason):
            raise HTTPException(422, "请填写本次确认量，有差异时须登记原因")
        values = (body.code, body.evidence, accepted, rejected, body.reason)
        with transaction(path) as conn:
            current = lookup(conn, code)
            prior = conn.execute("SELECT code,evidence,accepted,rejected,reason FROM receipt "
                                 "WHERE dispatch=? AND (code=? OR evidence=?)", (code, body.code, body.evidence)).fetchone()
            if prior:
                if tuple(prior) == values:
                    return current
                raise HTTPException(409, "回执编号或凭证已经使用")
            if mod_id == "automotive-sales-service-industry":
                if any(units(current[k]) % 1000 for k in ("expected", "accepted", "rejected", "outstanding")):
                    raise HTTPException(409, "历史车辆数量非整数，请先核对原单据")
                if accepted % 1000 or rejected % 1000:
                    raise HTTPException(422, "车辆验收量和差异量须分别为整数辆")
            if _packaging_count(mod_id, current["unit"]):
                # Check individual historical receipts, not only their potentially integral sum.
                legacy_fraction = conn.execute(
                    "SELECT 1 FROM receipt WHERE dispatch=? "
                    "AND (accepted % 1000 != 0 OR rejected % 1000 != 0) LIMIT 1",
                    (code,),
                ).fetchone()
                if units(current["expected"]) % 1000 or legacy_fraction:
                    raise HTTPException(409, f"历史{current['unit']}数非整数，请先核对原单据")
                if accepted % 1000 or rejected % 1000:
                    raise HTTPException(422, f"包装验收量和差异量须分别为整数{current['unit']}")
            if mod_id == "electronics-appliance-industry":
                _validate_electronics_serial(conn, current, body, accepted, rejected)
            if mod_id == "automotive-components-industry":
                _validate_automotive_label(current, body, accepted, rejected)
            if mod_id == "textile-apparel-industry":
                _validate_textile_cut(current, body, accepted, rejected)
            if mod_id == "pharma-medical-industry":
                _validate_medical_receipt(current, body, accepted, rejected)
            if current["revision"] != body.revision or accepted + rejected > units(current["outstanding"]):
                raise HTTPException(409, "单据已变更或本次确认量超过未交接量")
            conn.execute("INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES(?,?,?,?,?,?)",
                         (code, *values))
            return lookup(conn, code)

    @router.post("/{code}/receipts/{receipt_code}/resolution", status_code=201)
    def resolve(code: Code, receipt_code: Code, body: DiscrepancyResolution,
                path: Path = Depends(storage)) -> dict:
        with transaction(path) as conn:
            receipt = conn.execute("SELECT rejected,evidence FROM receipt WHERE dispatch=? AND code=?",
                                   (code, receipt_code)).fetchone()
            if receipt is None:
                raise HTTPException(404, "找不到对应的交接回执")
            if not receipt["rejected"] or receipt["evidence"] == body.evidence:
                raise HTTPException(422, "只可对有差异的回执登记处置，须提供独立的处置凭证")
            values = (code, receipt_code, body.outcome, body.evidence, body.note)
            prior = conn.execute(
                "SELECT dispatch,receipt,outcome,evidence,note FROM discrepancy_resolution "
                "WHERE dispatch=? AND (receipt=? OR evidence=?)",
                (code, receipt_code, body.evidence),
            ).fetchone()
            if prior and tuple(prior) != values:
                raise HTTPException(409, "此差异已处置或处置凭证已使用")
            if not prior:
                conn.execute("INSERT INTO discrepancy_resolution(dispatch,receipt,outcome,evidence,note) "
                             "VALUES(?,?,?,?,?)", values)
            return lookup(conn, code)

    app.include_router(router)
