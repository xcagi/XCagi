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
from app.mod_sdk.construction_business import connect, record, record_page
from app.mod_sdk.owner_workspace import owner_workspace
from app.mod_sdk.software_delivery import (
    VERIFIED_RETESTS,
    SupersedeDraft,
    prepare_evidence,
    register_supersession,
)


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

    # Each installed contract owns its parent links and completion stages.
    chain = contract.get("project_delivery_chain", [])
    parents = {
        child: next(f for f in entities[child]["fields"] if f.get("target") == parent)
        for parent, child in zip(chain, chain[1:])
    }

    # Opt-in direct parent/child completion contract; unrelated industry flows are unchanged.
    completion_parents = {
        entity_id: next(
            field for field in entity["fields"]
            if field["key"] == entity["completion_parent"] and field["type"] == "reference"
        )
        for entity_id, entity in entities.items()
        if "completion_parent" in entity
    }

    def require_open_completion_parent(conn, entity_id, values):
        link = completion_parents.get(entity_id)
        if link is None:
            return
        parent_id = link["target"]
        parent = read(conn, parent_id, values[link["key"]])
        if parent is None:
            raise ValueError("missing or unauthorized related record")
        if parent["stage"] == len(entities[parent_id]["statuses"]) - 1:
            raise HTTPException(409, "关联记录已结案，无法追加业务记录")

    def require_completed_children(conn, entity_id, code):
        for child_id, link in completion_parents.items():
            if link["target"] != entity_id:
                continue
            unfinished = conn.execute(
                "SELECT 1 FROM business_records WHERE section=? AND stage<>? "
                "AND json_extract(data, ?)=? LIMIT 1",
                (child_id, len(entities[child_id]["statuses"]) - 1, "$." + link["key"], code),
            ).fetchone()
            if unfinished is not None:
                raise HTTPException(409, f"请先完成关联的{entities[child_id]['label']}记录")

    def require_open_project(conn, entity_id, values):
        while entity_id in parents:
            link = parents[entity_id]
            entity_id = link["target"]
            parent = read(conn, entity_id, values[link["key"]])
            if parent is None:
                raise ValueError("missing or unauthorized related record")
            if entity_id == chain[0] and parent["stage"] == len(entities[entity_id]["statuses"]) - 1:
                raise HTTPException(409, "项目已验收，无法追加业务记录")
            values = json.loads(parent["data"])

    def require_project_delivery(conn, code):
        prepare_evidence(conn)
        # Keep each level scoped through its actual parent, inside the same write transaction.
        parent_codes = "SELECT code FROM business_records WHERE section=? AND code=?"
        params = [chain[0], code]
        parent_count = 1
        for child in chain[1:]:
            key = parents[child]["key"]
            child_query = (
                " FROM business_records WHERE section=? "
                f"AND json_extract(data, ?) IN ({parent_codes})"
            )
            child_params = [child, "$." + key, *params]
            last_stage = len(entities[child]["statuses"]) - 1
            # A failed test is immutable evidence. A later verified run of the same
            # case on the same change can satisfy it without rewriting that history.
            count, covered, unfinished = conn.execute(
                VERIFIED_RETESTS + """SELECT count(*), count(DISTINCT json_extract(data, ?)),
                    count(*) FILTER (WHERE stage<>? AND NOT (
                        (section='tests' AND EXISTS (
                            SELECT 1 FROM verified_retests WHERE failed_code=business_records.code
                        )) OR (section='deliveries' AND stage=0 AND delivery_supersession IS NOT NULL
                            AND EXISTS (
                                SELECT 1 FROM business_records replacement
                                JOIN verified_retests ON passed_code=json_extract(replacement.data, '$.test_id')
                                WHERE replacement.section='deliveries' AND replacement.stage=2
                                AND replacement.code=json_extract(business_records.delivery_supersession, '$.replacement_code')
                                AND replacement.revision=json_extract(business_records.delivery_supersession, '$.replacement_revision')
                                AND failed_code=json_extract(business_records.data, '$.test_id')
                            )
                        )
                    ))""" + child_query,
                ["$." + key, last_stage, *child_params],
            ).fetchone()
            if not count or unfinished or (child != chain[-1] and covered != parent_count):
                raise HTTPException(409, f"请先完成本项目的{entities[child]['label']}记录")
            parent_count = count
            parent_codes, params = "SELECT code" + child_query, child_params

    def present(row: sqlite3.Row, conn) -> dict:
        value = record(row)
        value.pop("executed_seq", None)
        receipt = value.pop("delivery_supersession", None)
        if receipt:
            value["supersession"] = json.loads(receipt)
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
    def list_records(entity_id: str, after: str = "", ref_field: str = "", ref_code: str = "",
                     path: Path = Depends(storage)):
        entity = entity_for(entity_id)
        if len(after) > 64:
            raise HTTPException(422, "分页参数过长")
        with closing(connect(path)) as conn, conn, contract_errors():
            conn.execute("BEGIN")
            rows = record_page(conn, entity, after, ref_field, ref_code)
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
            require_open_project(conn, entity_id, values)
            require_open_completion_parent(conn, entity_id, values)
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
            if "delivery_supersession" in row.keys() and row["delivery_supersession"]:
                raise HTTPException(409, "已关联替代签收，原草稿保留")
            states, stage = entity["statuses"], row["stage"]
            if stage + 1 >= len(states):
                raise HTTPException(409, "已到最终状态")
            if stage + 1 == len(states) - 1:
                require_completed_children(conn, entity_id, code)
            if chain and entity_id == chain[0] and stage + 1 == len(states) - 1:
                require_project_delivery(conn, code)
            resolve = resolve_with(conn)
            proposed = domain.advance(
                contract, entity_id, json.loads(row["data"]),
                states[stage], states[stage + 1], resolve,
            )
            check_commitment_limit(
                conn, entity, code, proposed["fields"], proposed["status"], resolve
            )
            if chain and entity_id == "tests" and proposed["status"] == "executed":
                prepare_evidence(conn)
                # BEGIN IMMEDIATE orders executions across connections. Legacy NULLs
                # have no proven execution order and cannot clear a failed test.
                conn.execute(
                    """UPDATE business_records SET executed_seq=(
                        SELECT COALESCE(MAX(executed_seq), 0) + 1 FROM business_records
                        WHERE executed_seq IS NOT NULL
                    ) WHERE section='tests' AND code=?""", (code,),
                )
            conn.execute(
                "UPDATE business_records SET stage=stage+1,revision=revision+1 WHERE section=? AND code=?",
                (entity_id, code),
            )
            return present(read(conn, entity_id, code), conn)

    if entities.get("deliveries", {}).get("supersede_failed_drafts"):
        @router.patch("/deliveries/{code}/supersede")
        def supersede(code: str, body: SupersedeDraft, request: Request, path: Path = Depends(storage)):
            with closing(connect(path)) as conn, conn, contract_errors():
                conn.execute("BEGIN IMMEDIATE")
                prepare_evidence(conn)
                draft = read(conn, "deliveries", code)
                replacement = read(conn, "deliveries", body.replacement_code)
                if draft is not None and not draft["delivery_supersession"]:
                    require_open_project(conn, "deliveries", json.loads(draft["data"]))
                register_supersession(conn, draft, replacement, body, get_logged_in_user(request).id)
                return present(read(conn, "deliveries", code), conn)

    app.include_router(router)
