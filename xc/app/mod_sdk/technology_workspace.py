"""Tenant-owned technology business records backed by the installed industry's contract."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from decimal import DecimalException
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.application.tenant_workspace_prefs import enterprise_intelligence_scope
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.mods.mod_auth import get_mod_context
from app.mod_sdk import industry_business_contract as domain
from app.mod_sdk.construction_business import connect, record
from app.mod_sdk.owner_workspace import owner_workspace


class CreateRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
    data: dict


class AdvanceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, ge=1)


@contextmanager
def contract_errors():
    try:
        yield
    except (ValueError, DecimalException) as exc:
        messages = {
            "business prerequisite is not satisfied": "业务前置条件尚未满足",
            "business budget exceeded": "累计承诺金额超过获批预算",
            "missing or unauthorized related record": "关联记录不存在或无权读取",
            "related record status is not eligible": "关联记录状态不满足要求",
            "record fields must exactly match the industry contract": "字段与业务表单不匹配",
            "business range is inverted": "业务范围的起止值不合法",
            "invalid enumerated value": "枚举值不在有效选项中",
        }
        raise HTTPException(422, messages.get(str(exc), "业务字段的类型、范围或精度不合法")) from None


def check_commitment_limit(
    conn: sqlite3.Connection, entity: dict, code: str, values: dict,
    target: str, resolve: domain.Resolver,
) -> None:
    """Check the declared limit inside the caller's owner-scoped write transaction."""
    limit = entity.get("commitment_limit")
    if not limit or target != limit["transition"]:
        return
    ref_key, amount = limit["reference"], limit["amount"]
    field = next(field for field in entity["fields"] if field["key"] == ref_key)
    parent = resolve(field["target"], values[ref_key])
    if parent is None:
        raise ValueError("missing or unauthorized related record")
    committed = conn.execute(
        "SELECT json_extract(data, ?) FROM business_records "
        "WHERE section=? AND code<>? AND stage>=? AND json_extract(data, ?)=?",
        ("$." + amount, entity["id"], code, entity["statuses"].index(target),
         "$." + ref_key, values[ref_key]),
    )
    domain.validate_commitment_budget(
        values[amount], parent.get(limit["maximum"]), (row[0] for row in committed)
    )


def register_workspace_routes(app, mod_id: str, path: Path) -> None:
    contract = json.loads(path.read_text(encoding="utf-8"))
    if contract["mod_id"] != mod_id or contract["schema_version"] != 1:
        raise ValueError("Technology workspace contract identity mismatch")
    entities = {entity["id"]: entity for entity in contract["entities"]}
    router = APIRouter(prefix=f"/api/mod/{mod_id}/workspace", tags=[f"mod-{mod_id}"])

    def storage(request: Request) -> Path:
        if get_mod_context(request).mod_id != mod_id:
            raise HTTPException(403, "扩展上下文不匹配")
        scope = enterprise_intelligence_scope(get_logged_in_user(request))
        if scope is None or not scope[1]:
            raise HTTPException(403, "需要有效企业主账号")
        return owner_workspace(mod_id, owner_id=scope[0]).file_path("business.db")

    def entity_for(entity_id: str) -> dict:
        if entity_id not in entities:
            raise HTTPException(404, "未知业务模块")
        return entities[entity_id]

    def read(conn, entity_id, code):
        return conn.execute(
            "SELECT * FROM business_records WHERE section=? AND code=?", (entity_id, code)
        ).fetchone()

    def resolve_with(conn):
        def related(entity_id, code):
            row = read(conn, entity_id, code)
            if row is None:
                return None
            return {
                **json.loads(row["data"]),
                "id": row["code"],
                "status": entities[entity_id]["statuses"][row["stage"]],
            }

        return related

    def present(row: sqlite3.Row, conn) -> dict:
        value = record(row)
        entity_id = row["section"]
        value["status"] = entities[entity_id]["statuses"][row["stage"]]
        value["metrics"] = (
            domain.metrics(contract, entity_id, value["data"], resolve_with(conn))
            if entities[entity_id].get("metrics") else {}
        )
        return value

    @router.get("")
    def workspace(path: Path = Depends(storage)):
        return {"name": contract["name"], "entities": contract["entities"]}

    @router.get("/{entity_id}")
    def list_records(entity_id: str, after: str = "", path: Path = Depends(storage)):
        entity_for(entity_id)
        if len(after) > 64:
            raise HTTPException(422, "分页参数过长")
        with closing(connect(path)) as conn, conn, contract_errors():
            conn.execute("BEGIN")
            rows = conn.execute(
                "SELECT * FROM business_records WHERE section=? AND code>? ORDER BY code LIMIT 101",
                (entity_id, after),
            ).fetchall()
            return {
                "records": [present(row, conn) for row in rows[:100]],
                "next_after": rows[99]["code"] if len(rows) > 100 else None,
            }

    @router.post("/{entity_id}", status_code=201)
    def create(entity_id: str, body: CreateRecord, path: Path = Depends(storage)):
        entity_for(entity_id)
        with closing(connect(path)) as conn, conn, contract_errors():
            conn.execute("BEGIN IMMEDIATE")
            values = domain.validate_record(contract, entity_id, body.data, resolve_with(conn))
            existing = read(conn, entity_id, body.code)
            if existing is not None:
                if json.loads(existing["data"]) != values:
                    raise HTTPException(409, "业务编号已有不同记录")
                return present(existing, conn)
            conn.execute(
                "INSERT INTO business_records(section,code,title,data) VALUES(?,?,?,?)",
                (entity_id, body.code, values.get("title") or values.get("name") or body.code,
                 json.dumps(values, ensure_ascii=False)),
            )
            return present(read(conn, entity_id, body.code), conn)

    @router.patch("/{entity_id}/{code}/advance")
    def advance(entity_id: str, code: str, body: AdvanceRecord, path: Path = Depends(storage)):
        entity = entity_for(entity_id)
        with closing(connect(path)) as conn, conn, contract_errors():
            conn.execute("BEGIN IMMEDIATE")
            row = read(conn, entity_id, code)
            if row is None:
                raise HTTPException(404, "记录不存在")
            if row["revision"] != body.revision:
                raise HTTPException(409, "记录版本已变更，请刷新")
            states, stage = entity["statuses"], row["stage"]
            if stage + 1 >= len(states):
                raise HTTPException(409, "已到最终状态")
            resolve = resolve_with(conn)
            proposed = domain.advance(
                contract, entity_id, json.loads(row["data"]),
                states[stage], states[stage + 1], resolve,
            )
            check_commitment_limit(
                conn, entity, code, proposed["fields"], proposed["status"], resolve
            )
            conn.execute(
                "UPDATE business_records SET stage=stage+1,revision=revision+1 WHERE section=? AND code=?",
                (entity_id, code),
            )
            return present(read(conn, entity_id, code), conn)

    app.include_router(router)
