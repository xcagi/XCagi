"""Construction-family business records. Reuse owner workspace and existing Mod admission.

No sample data, financial posting, contract execution or ERP shadow ledgers.
External ERP references are labels until the authoritative integration is implemented.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods.mod_auth import get_mod_context
from app.mod_sdk.owner_workspace import owner_workspace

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
            elif kind in {"money", "positive", "percent"}:
                if len(value) > 24:
                    raise ValueError
                number = Decimal(value)
                if not number.is_finite() or abs(number) > Decimal("999999999999"):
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
        except (ValueError, InvalidOperation):
            raise HTTPException(422, f"{field['label']}格式或范围不合法") from None
        clean[key] = value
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


def check_links(conn: sqlite3.Connection, section: dict, data: dict) -> None:
    for field in section["fields"]:
        target = field.get("ref")
        if target and conn.execute(
            "SELECT 1 FROM business_records WHERE section=? AND code=?",
            (target, data[field["key"]]),
        ).fetchone() is None:
            raise HTTPException(422, f"{field['label']}不存在")


def record(row: sqlite3.Row) -> dict:
    result = dict(row)
    result["data"] = json.loads(result["data"])
    return result


def register_workspace_routes(app, mod_id: str, manifest_path: Path) -> None:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["id"] != mod_id:
        raise ValueError("industry workspace identity mismatch")
    config = manifest["construction_business"]
    if config["schema_version"] != 1:
        raise ValueError("unknown construction business schema")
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
    def list_records(section_id: str, after: str = "", path: Path = Depends(storage)) -> dict:
        section_for(section_id)
        if len(after) > 64:
            raise HTTPException(422, "分页参数不合法")
        with closing(connect(path)) as conn:
            rows = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code>? ORDER BY code LIMIT 101",
                (section_id, after),
            ).fetchall()
        return {"records": [record(row) for row in rows[:100]],
                "next_after": rows[99]["code"] if len(rows) > 100 else None}

    @router.post("/workspace/{section_id}", status_code=201)
    def create(section_id: str, body: dict, path: Path = Depends(storage)) -> dict:
        section = section_for(section_id)
        code, title = body.get("code"), body.get("title")
        if (not isinstance(code, str) or not _CODE.fullmatch(code)
                or not isinstance(title, str) or not title.strip() or len(title) > 200
                or set(body) != {"code", "title", "data"} or not isinstance(body["data"], dict)):
            raise HTTPException(422, "业务编号、名称或字段不合法")
        data = validate_fields(section, body["data"])
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            check_links(conn, section, data)
            existing = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone()
            if existing is not None:
                if existing["title"] == title.strip() and json.loads(existing["data"]) == data:
                    return record(existing)
                raise HTTPException(409, "业务编号已存在，请勿重复建立记录")
            conn.execute(
                "INSERT INTO business_records(section,code,title,data) VALUES(?,?,?,?)",
                (section_id, code, title.strip(), json.dumps(data, ensure_ascii=False)),
            )
            return record(conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone())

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
            if row["stage"] >= len(section["states"]) - 1:
                raise HTTPException(409, "已到最终登记状态")
            conn.execute(
                "UPDATE business_records SET stage=stage+1,revision=revision+1 WHERE section=? AND code=?",
                (section_id, code),
            )
            return record(conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code=?", (section_id, code)
            ).fetchone())

    app.include_router(router, prefix=f"/api/mod/{mod_id}")
