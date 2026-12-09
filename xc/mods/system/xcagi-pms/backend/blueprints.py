"""Mount the installed cross-industry project workspace on the shared records service."""

import json
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.mod_sdk.construction_business import connect
from app.mod_sdk.technology_workspace import (
    register_workspace_routes,
    verify_workspace_read,
    workspace_access,
)

MOD_ID = "xcagi-pms"
PERMISSIONS = ("project.view", "project.edit")


def register_fastapi_routes(app, mod_id: str) -> None:
    if mod_id != MOD_ID:
        raise ValueError("PMS module identity mismatch")
    contract = Path(__file__).resolve().parents[1] / "config" / "business.json"
    register_workspace_routes(app, mod_id, contract, install_permissions=PERMISSIONS)

    entities = json.loads(contract.read_text(encoding="utf-8"))["entities"]
    final_stage = {entity["id"]: len(entity["statuses"]) - 1 for entity in entities}
    router = APIRouter(prefix=f"/api/mod/{mod_id}/workspace")

    @router.get("/projects/{code}/progress")
    def project_progress(code: str, request: Request) -> dict:
        path, _ = workspace_access(request, mod_id, PERMISSIONS, require_mod_context=True)
        as_of = date.today().isoformat()
        with closing(connect(path)) as conn, conn:
            conn.execute("BEGIN")
            exists = conn.execute(
                "SELECT 1 FROM business_records WHERE section='projects' AND code=?", (code,)
            ).fetchone()
            if exists is None:
                raise HTTPException(404, "项目不存在")
            rows = conn.execute(
                """WITH milestones AS (
                    SELECT * FROM business_records
                    WHERE section='milestones' AND json_extract(data, '$.project_id')=?
                ), children AS (
                    SELECT section, stage, data, ? AS terminal FROM milestones
                    UNION ALL
                    SELECT section, stage, data, ? FROM business_records
                    WHERE section='tasks'
                      AND json_extract(data, '$.milestone_id') IN (SELECT code FROM milestones)
                )
                SELECT section, count(*) AS total, count(*) FILTER (WHERE stage=terminal) AS completed,
                       count(*) FILTER (WHERE stage<>terminal AND json_extract(data, '$.due_on')<?) AS overdue
                FROM children GROUP BY section""",
                (code, final_stage["milestones"], final_stage["tasks"], as_of),
            ).fetchall()
        counts = {key: {"total": 0, "completed": 0, "overdue": 0} for key in ("milestones", "tasks")}
        for row in rows:
            counts[row["section"]] = {key: row[key] for key in ("total", "completed", "overdue")}
        return {"as_of": as_of, **counts}

    app.include_router(router)


def mod_init():
    """The shared workspace creates the tenant ledger on first use."""


def verify_delivery(request):
    return verify_workspace_read(request, MOD_ID, PERMISSIONS, "projects")
