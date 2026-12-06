"""Authenticated downloads for verified Agent artifacts."""

from __future__ import annotations

from fastapi import Depends
from fastapi.responses import JSONResponse, Response

from app.application.agent_orchestrator import AgentOrchestrator
from app.fastapi_routes.domains.agent.route_support import owned_run as _owned_run
from app.fastapi_routes.domains.agent.task_routes import router
from app.infrastructure.auth.agent_principal import AgentPrincipal, require_agent_principal


@router.get("/api/agent/runs/{run_id}/artifacts/{artifact_id}", response_model=None)
def download_agent_artifact(
    run_id: str,
    artifact_id: str,
    principal: AgentPrincipal = Depends(require_agent_principal),
) -> Response:
    from urllib.parse import quote

    from app.application.agent_orchestrator.artifact_files import read_owned_run_file

    orchestrator = AgentOrchestrator()
    run, error = _owned_run(orchestrator, run_id, principal)
    if error is not None:
        return error
    artifact = (
        next((item for item in run.artifacts if item.artifact_id == artifact_id), None)
        if run
        else None
    )
    if run is None or artifact is None or artifact.artifact_type not in {"file", "office_document"}:
        return JSONResponse({"success": False, "message": "文件不存在"}, status_code=404)
    from app.domain.office_draft import DRAFT, OFFICE_ACTION

    if DRAFT in artifact.metadata or any(
        (s.tool_id, s.action) == OFFICE_ACTION and DRAFT in s.params for s in run.steps
    ):
        from app.infrastructure.xiaox.receipts import intermediate_artifact_records

        marker = artifact.metadata.get(DRAFT)
        parent_id = (run.metadata.get("runtime_context") or {}).get("parent_run_id")
        parent = orchestrator.get_run(parent_id) if parent_id else None
        version = {
            "run_id": run_id,
            "artifact_id": artifact_id,
            "sha256": artifact.metadata.get("sha256"),
        }
        original_actor = (
            (parent.metadata.get("runtime_context") or {}) if parent else {}
        )
        if (
            not isinstance(marker, dict)
            or parent is None
            or not principal.actor_authorization
            or principal.actor_authorization
            != original_actor.get("_actor_authorization")
            or (principal.mod_authorization or None)
            != (original_actor.get("_mod_authorization") or None)
            or not next(
                intermediate_artifact_records(
                    parent,
                    orchestrator.get_run,
                    version=version,
                    drafts=True,
                    source_key=marker.get("request_key"),
                ),
                None,
            )
        ):
            return JSONResponse({"success": False, "message": "草稿版本不可用"}, status_code=403)
    try:
        content = read_owned_run_file(run, artifact)
    except (OSError, ValueError, KeyError):
        return JSONResponse(
            {"success": False, "message": "文件不可用，请重新导出"}, status_code=410
        )
    return Response(
        content=content,
        media_type=artifact.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(artifact.name, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Artifact-SHA256": artifact.metadata["sha256"],
            "X-Artifact-Size": str(len(content)),
        },
    )
