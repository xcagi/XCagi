"""Original HTTP upload, clarification queue, durable document identity and real workbook read."""

from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.application.agent_orchestrator.orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_dispatcher import AgentTaskDispatcher
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.attachment_artifacts.router import router as attachments
from app.application.workflow.clarification_node import build_clarify_node
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.db.models.elt import EltUpload
from app.fastapi_routes.domains.agent.agent_routes import router as agent_runs
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _workbook(header):
    book = Workbook()
    book.active.append([header, "amount"])
    book.active.append(["tea", 12])
    with BytesIO() as stream:
        book.save(stream)
        body = stream.getvalue()
    book.close()
    return body


@pytest.mark.parametrize(
    "scenario",
    ["valid", "after_queue", "foreign_owner", "foreign_tenant", "expired", "wrong_digest"],
)
def test_original_workbook_form_reopens_the_same_owned_bytes(
    trusted_actor, monkeypatch, tmp_path, scenario
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    actor = trusted_actor(user_id=7, tenant_id=7, role="admin")
    runs = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository._agent_run_repository", runs
    )
    monkeypatch.setattr(
        "app.application.agent_orchestrator.task_execution_repository._task_execution_repository",
        queue,
    )
    app = FastAPI()
    app.include_router(attachments)
    app.include_router(agent_runs)
    clarification = build_clarify_node(
        "请选择工作簿",
        ambient={
            "target_node_id": "book",
            "clarification": {
                "reason": "missing_required",
                "missing_fields": ["file_path"],
            },
        },
    )
    target = WorkflowNode(
        node_id="book", tool_id="excel_analysis", action="structure", params={"header_row": 1}
    )
    with tenant_scope(7), TestClient(app, headers=actor.headers) as client:
        run = AgentOrchestrator(repository=runs).start_run_from_plan(
            user_id="7",
            message="分析工作簿结构",
            runtime_context=actor.context,
            plan=PlanGraph(
                plan_id="book-analysis", intent="analyze", nodes=[clarification, target]
            ),
        )
        assert run.status == "waiting_user"
        form = run.final_output["clarification"]
        assert form["fields"][0]["input_kind"] == "workbook_upload"
        body = _workbook("product")
        upload = client.post("/api/attachments/", files={"files": ("source.xlsx", body)})
        assert upload.status_code == 200, upload.text
        upload_id = upload.json()["results"][0]["artifact"]["elt_upload_id"]
        assert upload_id
        answer = {
            "step_id": form["step_id"],
            "parameters": {"file_path": upload_id},
            "file_upload_id": upload_id,
        }
        path = f"/api/agent/runs/{run.run_id}/clarification"
        assert client.post(path, json={**answer, "file_upload_id": None}).status_code == 400
        changes = {
            "foreign_owner": ("owner_user_id", 8),
            "foreign_tenant": ("tenant_id", 8),
            "expired": ("expires_at", datetime(2000, 1, 1)),
            "wrong_digest": ("sha256", "a" * 64),
        }
        if scenario in changes:
            original = runs.get(run.run_id).to_dict()
            field, changed = changes[scenario]
            with actor.factory.begin() as db:
                setattr(db.get(EltUpload, upload_id), field, changed)
            assert client.post(path, json=answer).status_code == 400
            assert runs.get(run.run_id).to_dict() == original
            assert queue.claim("unexpected-worker", lease_seconds=30, run_id=run.run_id) is None
            return
        accepted = client.post(path, json=answer)
        assert accepted.status_code == 202, accepted.text
        assert client.post(path, json=answer).status_code == 400
        reopened = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
        queued = reopened.get(run.run_id)
        context = queued.metadata["runtime_context"]
        assert context["_clarification_workbook_digests"] == {upload_id: sha256(body).hexdigest()}
        assert context["attachment_upload_ids"] == [upload_id]
        if scenario == "after_queue":
            changed = _workbook("revision")
            with actor.factory.begin() as db:
                row = db.get(EltUpload, upload_id)
                replacement = Path(row.storage_path).with_suffix(".new")
                replacement.write_bytes(changed)
                replacement.replace(row.storage_path)
                row.sha256 = sha256(changed).hexdigest()
                row.size_bytes = len(changed)
        worker = "original-workbook"
        claim = queue.claim(worker, lease_seconds=60, run_id=run.run_id)
        assert claim and claim.execution_count == 1
        AgentTaskDispatcher(run_repository=reopened, execution_repository=queue)._execute_claim(
            claim, worker
        )
        settled = reopened.get(run.run_id)
        assert queue.claim(worker, lease_seconds=30, run_id=run.run_id) is None
        if scenario == "after_queue":
            assert settled.status != "completed"
            assert settled.steps[1].output.get("error_code") == "spreadsheet_access_denied"
        else:
            assert settled.status == "completed", (
                settled.status,
                settled.error,
                settled.steps[1].output,
            )
            output = settled.steps[1].output
            assert output["data"]["columns"] == ["product", "amount"]
            assert output["source_sha256"] == sha256(body).hexdigest()
