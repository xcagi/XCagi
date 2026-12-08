"""Owner-local software delivery evidence, stored on the original draft."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class SupersedeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(strict=True, ge=1)
    replacement_code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]


# Same development code in an owner-local ledger implies the same requirement and project.
# Old records without a witnessed execution sequence cannot establish that a rerun came later.
VERIFIED_RETESTS = """
WITH verified_retests AS (
    SELECT failed.code AS failed_code, passed.code AS passed_code
    FROM business_records failed JOIN business_records passed
        ON passed.section='tests' AND passed.stage=2
        AND passed.executed_seq > failed.executed_seq
        AND json_extract(passed.data, '$.development_id')=json_extract(failed.data, '$.development_id')
        AND json_extract(passed.data, '$.case_id')=json_extract(failed.data, '$.case_id')
        AND json_extract(passed.data, '$.outcome')='pass'
    WHERE failed.section='tests' AND failed.stage=1 AND json_extract(failed.data, '$.outcome')='fail'
)
"""


def prepare_evidence(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(business_records)")}
    if "executed_seq" not in columns:
        conn.execute("ALTER TABLE business_records ADD COLUMN executed_seq INTEGER")
    if "delivery_supersession" not in columns:
        conn.execute("ALTER TABLE business_records ADD COLUMN delivery_supersession TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS business_test_execution_order "
        "ON business_records(executed_seq) WHERE executed_seq IS NOT NULL"
    )


def register_supersession(conn, draft, replacement, command: SupersedeDraft, actor_id: int) -> None:
    """Both original business documents retain their identities, fields and stages."""
    if draft is None or replacement is None:
        raise HTTPException(404, "原草稿或替代交付不存在")
    request = {
        "draft_code": draft["code"],
        "draft_revision": command.revision,
        "replacement_code": command.replacement_code,
        "reason": command.reason,
        "actor_id": actor_id,
    }
    if draft["delivery_supersession"]:
        existing = json.loads(draft["delivery_supersession"])
        if all(existing.get(k) == v for k, v in request.items()):
            return
        raise HTTPException(409, "已有不同的草稿替代回执")
    if draft["revision"] != command.revision or draft["stage"] != 0:
        raise HTTPException(409, "只能处理原版本的待提交草稿")
    if draft["code"] == replacement["code"] or replacement["stage"] != 2:
        raise HTTPException(409, "替代交付必须是另一份已签收原件")
    failed = json.loads(draft["data"])["test_id"]
    passed = json.loads(replacement["data"])["test_id"]
    if not conn.execute(
        VERIFIED_RETESTS + "SELECT 1 FROM verified_retests WHERE failed_code=? AND passed_code=?",
        (failed, passed),
    ).fetchone():
        raise HTTPException(409, "替代交付须对应同一研发变更、同一用例且实际晚于失败的已通过复测")
    receipt = {
        **request,
        "failed_test": failed,
        "verified_retest": passed,
        "replacement_revision": replacement["revision"],
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    conn.execute(
        "UPDATE business_records SET delivery_supersession=?,revision=revision+1 "
        "WHERE section='deliveries' AND code=? AND revision=?",
        (json.dumps(receipt, ensure_ascii=False), draft["code"], command.revision),
    )
