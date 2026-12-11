"""Manifest-driven industry business records. Reuse owner workspace and existing Mod admission.

No sample data, financial posting, contract execution or ERP shadow ledgers.
External ERP references are labels until the authoritative integration is implemented.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import (
    Column,
    Index,
    MetaData,
    Table,
    bindparam,
    func,
    literal,
    literal_column,
    select,
)
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateIndex

from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods.mod_auth import get_mod_context
from app.mod_sdk.owner_workspace import owner_workspace

_CANCELLED = -1
_CODE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def validate_fields(section: dict, values: dict) -> dict:
    if set(values) != {field["key"] for field in section["fields"]}:
        raise HTTPException(422, "字段不完整或包含未知字段")
    clean = {}
    for field in section["fields"]:
        key = field["key"]
        value = values[key]
        if not isinstance(value, str) or not value.strip() or len(value) > 1000:
            raise HTTPException(422, f"{field['label']}必填且最多1000字符")
        value = value.strip()
        kind = field["type"]
        try:
            if kind == "date":
                value = date.fromisoformat(value).isoformat()
            elif kind == "datetime":
                instant = datetime.fromisoformat(value)
                if instant.utcoffset() is None:
                    raise ValueError
                value = instant.astimezone(UTC).isoformat(timespec="microseconds")
            elif kind == "positive_integer":
                if not re.fullmatch(r"[1-9][0-9]{0,7}", value):
                    raise ValueError
            elif kind == "choice":
                if value not in field["choices"]:
                    raise ValueError
            elif kind in {"money", "positive", "percent"}:
                if len(value) > 24:
                    raise ValueError
                number = Decimal(value)
                if not number.is_finite() or number.copy_abs() > Decimal("999999999999"):
                    raise ValueError
                if number < 0 or (kind == "positive" and number <= 0):
                    raise ValueError
                if kind == "percent" and number > 100:
                    raise ValueError
                if kind == "money" and number != number.quantize(Decimal("0.01")):
                    raise ValueError
                if number.as_tuple().exponent < -6:
                    raise ValueError
                value = format(number, "f")
            if field.get("ref") and not _CODE.fullmatch(value):
                raise ValueError
        except (ValueError, DecimalException, OverflowError):
            raise HTTPException(422, f"{field['label']}格式或范围不合法") from None
        clean[key] = value
    period = section.get("period")
    if period:
        start, end = clean[period["start"]], clean[period["end"]]
        allow_same_day = (
            period.get("allow_same_day")
            and not (period.get("exclusive_resource") or period.get("exclusive_resources"))
            and {period["start"], period["end"]}
            <= {field["key"] for field in section["fields"] if field["type"] == "date"}
        )
        if start > end or (start == end and not allow_same_day):
            detail = "结束日期不能早于开始日期" if allow_same_day else "结束时间须晚于开始时间"
            raise HTTPException(422, detail)
    return clean


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS business_records (
            section TEXT NOT NULL, code TEXT NOT NULL, title TEXT NOT NULL,
            data TEXT NOT NULL, stage INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(section, code))"""
        )
        conn.commit()
        return conn
    except BaseException:
        conn.close()
        raise


def check_links(
    conn: sqlite3.Connection, section: dict, data: dict, sections: dict | None = None
) -> None:
    for field in section["fields"]:
        target = field.get("ref")
        if not target:
            continue
        row = conn.execute(
            "SELECT stage FROM business_records WHERE section=? AND code=?",
            (target, data[field["key"]]),
        ).fetchone()
        if row is None:
            raise HTTPException(422, f"{field['label']}不存在")
        if row["stage"] == _CANCELLED:
            raise HTTPException(409, f"{field['label']}已撤销")
        if field.get("requires_open") and row["stage"] == len(sections[target]["states"]) - 1:
            raise HTTPException(409, f"{field['label']}已结案")


@lru_cache(maxsize=128)
def _reservation_statements(resource: str, start: str, end: str) -> tuple[str, str]:
    """Compile the installed JSON paths identically in the index and its range probe."""
    records = Table(
        "business_records", MetaData(), Column("section"), Column("data"), Column("stage")
    )

    def field(key):
        return func.json_extract(records.c.data, literal("$." + key, literal_execute=True))

    active = records.c.stage >= literal_column("0")
    resource_value, end_value = field(resource), field(end)
    index = Index(
        f"reservation_{len(resource)}_{resource}_{end}",
        records.c.section,
        resource_value,
        end_value,
        sqlite_where=active,
    )
    probe = (
        select(literal_column("1"))
        .where(
            records.c.section == bindparam("section", required=False),
            active,
            resource_value == bindparam("resource", required=False),
            end_value > bindparam("start", required=False),
            field(start) < bindparam("end", required=False),
        )
        .limit(literal_column("1"))
        .offset(literal_column("0"))
    )
    dialect = sqlite.dialect(paramstyle="named")
    # Only manifest JSON paths are literals. All business values remain driver parameters.
    return (
        str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)),
        str(probe.compile(dialect=dialect, compile_kwargs={"render_postcompile": True})),
    )


def check_reservation(conn: sqlite3.Connection, section: dict, data: dict) -> None:
    period = section.get("period", {})
    resources = period.get("exclusive_resources", [])
    if resource := period.get("exclusive_resource"):
        resources = [*resources, resource]
    for resource in resources:
        start, end = period["start"], period["end"]
        # SQLite matches expression indexes only when JSON paths are SQL literals.
        # These identifiers come from installed contracts. Never interpolate record data.
        if not all(
            isinstance(key, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
            for key in (resource, start, end)
        ):
            raise ValueError("invalid reservation field in industry contract")
        create_index, probe = _reservation_statements(resource, start, end)
        conn.execute(create_index)
        conflict = conn.execute(
            probe,
            {
                "section": section["id"],
                "resource": data[resource],
                "start": data[start],
                "end": data[end],
            },
        ).fetchone()
        if conflict:
            raise HTTPException(409, "该资源在所选日期已被预约")


def check_record_limits(conn: sqlite3.Connection, section: dict, data: dict) -> None:
    # All conditions run after the idempotency check in the create write transaction.
    keys = section.get("unique_fields", [])
    if keys:
        conditions = " AND ".join("json_extract(data, ?)=?" for _ in keys)
        params = [value for key in keys for value in ("$." + key, data[key])]
        duplicate = conn.execute(
            "SELECT 1 FROM business_records WHERE section=? AND stage>=0 AND "
            + conditions
            + " LIMIT 1",
            (section["id"], *params),
        ).fetchone()
        if duplicate:
            raise HTTPException(409, "该业务关联已登记")
    limit = section.get("parent_limit")
    if not limit:
        return
    link = next(field for field in section["fields"] if field["key"] == limit["ref"])
    parent_code = data[link["key"]]
    maximum = conn.execute(
        "SELECT json_extract(data, ?) FROM business_records WHERE section=? AND code=?",
        ("$." + limit["maximum"], link["ref"], parent_code),
    ).fetchone()[0]
    scope = (section["id"], "$." + link["key"], parent_code)
    predicate = " FROM business_records WHERE section=? AND stage>=0 AND json_extract(data, ?)=?"
    if quantity := limit.get("quantity"):
        # Currency stays decimal from the HTTP input to the final comparison.
        used = conn.execute("SELECT json_extract(data, ?)" + predicate, ("$." + quantity, *scope))
        allocated = sum((Decimal(row[0]) for row in used), start=Decimal(data[quantity]))
    else:
        allocated = conn.execute("SELECT count(*)" + predicate, scope).fetchone()[0] + 1
    if allocated > Decimal(maximum):
        raise HTTPException(409, "本次登记超出关联记录的额度或人数上限")


def check_verification_parent(conn, section, data, sections):
    if not (key := section.get("verify_parent_started")):
        return
    parent = next(field["ref"] for field in section["fields"] if field["key"] == key)
    work = conn.execute(
        "SELECT stage FROM business_records WHERE section=? AND code=?", (parent, data.get(key))
    ).fetchone()
    if work is None or not 0 < work["stage"] < len(sections[parent]["states"]) - 1:
        raise HTTPException(409, "关联施工工单必须处于施工中，才能核对验收凭据")


def _check_restaurant_seating(conn, data):
    occupied = conn.execute(
        "SELECT 1 FROM business_records WHERE section='bookings' AND stage=1 "
        "AND json_extract(data, '$.resource')=? LIMIT 1",
        (data["resource"],),
    ).fetchone()
    if occupied:
        raise HTTPException(409, "该餐桌仍有已入座未清台的订桌单，请先完成原桌交接")


def check_completion(conn: sqlite3.Connection, section: dict, code: str, sections: dict) -> None:
    for link in section.get("complete_with", []):
        child = sections[link["section"]]
        # Each active child must be complete. Resource archives can have no reservations.
        row = conn.execute(
            """SELECT count(*) AS total, min(stage) AS earliest_stage FROM business_records
            WHERE section=? AND stage>=0 AND json_extract(data, ?)=?""",
            (child["id"], "$." + link["field"], code),
        ).fetchone()
        if not row["total"] and link.get("optional"):
            continue
        if not row["total"] or row["earliest_stage"] < len(child["states"]) - 1:
            raise HTTPException(409, f"请先完成关联的{child['label']}记录")


def record(row: sqlite3.Row) -> dict:
    result = dict(row)
    result["data"] = json.loads(result["data"])
    return result


def record_page(
    conn: sqlite3.Connection, section: dict, after: str, ref_field: str, ref_code: str
) -> list[sqlite3.Row]:
    if len(after) > 64:
        raise HTTPException(422, "分页参数不合法")
    query = "SELECT * FROM business_records WHERE section=? AND code>?"
    params = [section["id"], after]
    if ref_field or ref_code:
        references = {
            field["key"] for field in section["fields"] if field.get("ref") or field.get("target")
        }
        if ref_field not in references or not _CODE.fullmatch(ref_code):
            raise HTTPException(422, "请选择本类单据的关联字段，并填写完整的关联业务编号")
        query += " AND json_extract(data, ?) = ?"
        params.extend(("$." + ref_field, ref_code))
    return conn.execute(query + " ORDER BY code LIMIT 101", params).fetchall()


def register_workspace_routes(
    app, mod_id: str, manifest_path: Path, *, config_key: str = "construction_business"
) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["id"] != mod_id:
        raise ValueError("industry workspace identity mismatch")
    config = manifest[config_key]
    if config["schema_version"] != 1:
        raise ValueError("unknown industry workspace schema")
    sections = {item["id"]: item for item in config["sections"]}
    router = APIRouter(tags=[f"mod-{mod_id}"])

    def storage(request: Request) -> Path:
        # Do not trust a client-provided tenant or bypass the path's Mod entitlement.
        if get_mod_context(request).mod_id != mod_id:
            raise HTTPException(403, "扩展上下文不匹配")
        user = get_logged_in_user(request)
        scope = enterprise_intelligence_scope(user)
        if scope is None or not scope[1]:
            raise HTTPException(403, "当前候选仅允许有效企业主账号维护")
        return owner_workspace(mod_id, owner_id=scope[0]).file_path("business.db")

    def section_for(section_id: str) -> dict:
        if section_id not in sections:
            raise HTTPException(404, "未知业务模块")
        return sections[section_id]

    @router.get("/workspace")
    def workspace(path: Path = Depends(storage)) -> dict:
        return {"name": manifest["name"], "sections": config["sections"]}

    @router.get("/workspace/{section_id}")
    def list_records(
        section_id: str,
        after: str = "",
        ref_field: str = "",
        ref_code: str = "",
        path: Path = Depends(storage),
    ) -> dict:
        section = section_for(section_id)
        with closing(connect(path)) as conn:
            rows = record_page(conn, section, after, ref_field, ref_code)
        return {
            "records": [record(row) for row in rows[:100]],
            "next_after": rows[99]["code"] if len(rows) > 100 else None,
        }

    @router.post("/workspace/{section_id}", status_code=201)
    def create(section_id: str, body: dict, path: Path = Depends(storage)) -> dict:
        section = section_for(section_id)
        code, title = body.get("code"), body.get("title")
        if (
            not isinstance(code, str)
            or not _CODE.fullmatch(code)
            or not isinstance(title, str)
            or not title.strip()
            or len(title) > 200
            or set(body) != {"code", "title", "data"}
            or not isinstance(body["data"], dict)
        ):
            raise HTTPException(422, "业务编号、名称或字段不合法")
        data = validate_fields(section, body["data"])
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone()
            if existing is not None:
                if existing["title"] == title.strip() and json.loads(existing["data"]) == data:
                    return record(existing)
                raise HTTPException(409, "业务编号已存在，请勿重复建立记录")
            check_links(conn, section, data, sections)
            check_reservation(conn, section, data)
            check_record_limits(conn, section, data)
            conn.execute(
                "INSERT INTO business_records(section,code,title,data) VALUES(?,?,?,?)",
                (section_id, code, title.strip(), json.dumps(data, ensure_ascii=False)),
            )
            return record(
                conn.execute(
                    "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
                ).fetchone()
            )

    @router.patch("/workspace/{section_id}/{code}/advance")
    def advance(section_id: str, code: str, body: dict, path: Path = Depends(storage)) -> dict:
        section = section_for(section_id)
        revision = body.get("revision")
        if set(body) != {"revision"} or type(revision) is not int or revision < 1:
            raise HTTPException(422, "须提供有效记录版本")
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "记录不存在")
            if row["revision"] != revision:
                raise HTTPException(409, "记录已变更，请刷新")
            if row["stage"] == _CANCELLED:
                raise HTTPException(409, "预订已撤销")
            if row["stage"] >= len(section["states"]) - 1:
                raise HTTPException(409, "已到最终登记状态")
            # Planned reservations may be adjacent, but actual seating must be exclusive.
            # The existing BEGIN IMMEDIATE serializes this check with seating and turnover.
            if mod_id == "restaurant-dining-industry" and section_id == "bookings" and row["stage"] == 0:
                _check_restaurant_seating(conn, json.loads(row["data"]))
            if row["stage"] + 1 == len(section["states"]) - 1:
                check_verification_parent(conn, section, json.loads(row["data"]), sections)
                check_completion(conn, section, code, sections)
            conn.execute(
                "UPDATE business_records SET stage=stage+1,revision=revision+1 WHERE section=? AND code=?",
                (section_id, code),
            )
            return record(
                conn.execute(
                    "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
                ).fetchone()
            )

    @router.patch("/workspace/{section_id}/{code}/cancel")
    def cancel_booking(
        section_id: str, code: str, body: dict, path: Path = Depends(storage)
    ) -> dict:
        section = section_for(section_id)
        if not section.get("allow_cancel_booking"):
            raise HTTPException(404, "该记录没有预订撤销操作")
        revision = body.get("revision")
        if set(body) != {"revision"} or type(revision) is not int or revision < 1:
            raise HTTPException(422, "须提供有效记录版本")
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "记录不存在")
            if row["stage"] == _CANCELLED and revision in (row["revision"], row["revision"] - 1):
                return record(row)
            if row["revision"] != revision or row["stage"] != 0:
                raise HTTPException(409, "仅可撤销当前版本尚未执行的预订")
            for child in sections.values():
                for field in child["fields"]:
                    if field.get("ref") != section_id:
                        continue
                    exists = conn.execute(
                        """SELECT 1 FROM business_records WHERE section=? AND stage>=0
                        AND json_extract(data, ?)=? LIMIT 1""",
                        (child["id"], "$." + field["key"], code),
                    ).fetchone()
                    if exists:
                        raise HTTPException(409, "已登记关联业务，请核对履约记录")
            conn.execute(
                "UPDATE business_records SET stage=?,revision=revision+1 WHERE section=? AND code=?",
                (_CANCELLED, section_id, code),
            )
            return record(
                conn.execute(
                    "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
                ).fetchone()
            )

    app.include_router(router, prefix=f"/api/mod/{mod_id}")
