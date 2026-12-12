"""Original HTTP upload, clarification queue, durable document identity and real workbook read."""

from datetime import datetime, timedelta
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


def _assert_answer_receipt(response, run_id, step_id):
    payload = response.json()
    assert payload["success"] is True
    assert payload["data"]["run_id"] == run_id
    step = next(item for item in payload["data"]["steps"] if item["step_id"] == step_id)
    assert step["tool_id"] == "clarify"
    assert step["status"] == "completed"
    assert step["output"]["answer_confirmed"] is True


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
    [
        "valid",
        "after_queue",
        "foreign_owner",
        "foreign_tenant",
        "expired",
        "wrong_digest",
        "deadline_accepted",
        "deadline_elapsed",
        "deadline_stop",
        "deadline_rollback",
    ],
)
def test_original_workbook_form_reopens_the_same_owned_bytes(
    trusted_actor, monkeypatch, tmp_path, scenario
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    if scenario.startswith("deadline_"):
        monkeypatch.setenv("XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES", "1")
    else:
        monkeypatch.delenv("XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES", raising=False)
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
        if not scenario.startswith("deadline_"):
            assert "input_deadline" not in form
        else:
            from app.application.agent_orchestrator import (
                clarification_deadlines,
                run_sql_repository,
            )

            receipt = form["input_deadline"]
            due = datetime.fromisoformat(receipt["at"])
            reopened = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
            assert (
                reopened.get(run.run_id).final_output["clarification"]["input_deadline"] == receipt
            )
            monkeypatch.delenv("XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES")
            now = due - timedelta(microseconds=1)
            monkeypatch.setattr(clarification_deadlines, "utc_now_iso", lambda: now.isoformat())
            monkeypatch.setattr(run_sql_repository, "utc_now_iso", lambda: now.isoformat())

            def scan():
                return clarification_deadlines.reconcile_input_deadlines(
                    repository=reopened, stopped=lambda: False, cursor={}
                )

            assert scan() == 0
            if scenario == "deadline_stop":
                reopened.request_task_control(run.run_id, "cancel", requested_by="7")
                assert client.post(path, json=answer).status_code < 500
                assert not any(
                    e.event_type == "step.clarification_answered"
                    for e in reopened.get(run.run_id).events
                )
                now = due
                assert scan() == 0
                return
            if scenario in {"deadline_elapsed", "deadline_rollback"}:
                now = due
                assert client.post(path, json=answer).status_code == 400
                original = reopened.get(run.run_id)
                assert original.status == "waiting_user" and original.tool_calls == []
                if scenario == "deadline_rollback":
                    with monkeypatch.context() as patch:

                        def unavailable(*args, **kwargs):
                            raise RuntimeError("isolated storage outage")

                        patch.setattr(reopened, "save_if_unchanged_in_session", unavailable)
                        with pytest.raises(RuntimeError, match="isolated storage outage"):
                            scan()
                    assert reopened.get(run.run_id).to_dict() == original.to_dict()
                assert scan() == 1
                assert scan() == 0
                assert client.post(path, json=answer).status_code == 400
                settled = reopened.get(run.run_id)
                assert settled.status == "blocked" and settled.steps[1].status == "pending"
                assert settled.final_output["error_code"] == "input_expired"
                assert settled.final_output["clarification"]["input_deadline"] == receipt
                assert (
                    sum(e.event_type == "step.clarification_expired" for e in settled.events) == 1
                )
                assert settled.tool_calls == []
                assert queue.claim("unexpected-worker", lease_seconds=30, run_id=run.run_id) is None
                return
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
        _assert_answer_receipt(accepted, run.run_id, answer["step_id"])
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


@pytest.mark.parametrize(
    "scenario",
    ["valid", "foreign_tenant", "foreign_owner", "expired", "digest", "after_queue", "late"],
)
def test_join_answer_binds_both_owned_workbooks_in_left_right_order(
    trusted_actor, monkeypatch, tmp_path, scenario
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "claims.sqlite"))
    monkeypatch.setenv("XCAGI_NATIVE_READ_CLARIFICATION_DEADLINES", "1")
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
    question = build_clarify_node(
        "按订单编号选择两个工作簿",
        ambient={
            "target_node_id": "join",
            "clarification": {"reason": "missing_required", "missing_fields": ["file_paths"]},
        },
    )
    target = WorkflowNode(
        node_id="join",
        tool_id="excel_join_compare",
        action="join",
        params={"join_keys": ["amount"]},
    )
    with tenant_scope(7), TestClient(app, headers=actor.headers) as client:
        run = AgentOrchestrator(repository=runs).start_run_from_plan(
            user_id="7",
            message="合并工作簿",
            runtime_context=actor.context,
            plan=PlanGraph(plan_id="book-join", intent="join", nodes=[question, target]),
        )
        assert run.status == "waiting_user", run.error
        form = run.final_output["clarification"]
        assert form["fields"][0]["input_kind"] == "workbook_pair"
        data = [_workbook("order"), _workbook("receipt")]
        ids = []
        for name, raw in zip(("order.xlsx", "receipt.xlsx"), data, strict=True):
            response = client.post("/api/attachments/", files={"files": (name, raw)})
            assert response.status_code == 200, response.text
            ids.append(response.json()["results"][0]["artifact"]["elt_upload_id"])
        original = runs.get(run.run_id).to_dict()
        path = f"/api/agent/runs/{run.run_id}/clarification"
        answer = {"step_id": form["step_id"], "parameters": {"file_paths": ids}}
        if scenario == "valid":
            for invalid in ([], ids[:1], ids + ids[:1], ids[:1] * 2, [ids[0], "bad.xlsx"]):
                bad = {**answer, "parameters": {"file_paths": invalid}}
                assert client.post(path, json=bad).status_code == 400
            assert client.post(path, json={**answer, "step_id": "old"}).status_code == 400
            assert runs.get(run.run_id).to_dict() == original
            assert queue.claim("unexpected", lease_seconds=30, run_id=run.run_id) is None
        changes = {
            "foreign_tenant": ("tenant_id", 8),
            "foreign_owner": ("owner_user_id", 8),
            "expired": ("expires_at", datetime(2000, 1, 1)),
            "digest": ("sha256", "0" * 64),
        }
        if scenario == "late":
            due = form["input_deadline"]["at"]
            monkeypatch.setattr(
                "app.application.agent_orchestrator.run_sql_repository.utc_now_iso", lambda: due
            )
        if scenario in changes:
            with actor.factory.begin() as db:
                setattr(db.get(EltUpload, ids[1]), *changes[scenario])
        if scenario in changes or scenario == "late":
            assert client.post(path, json=answer).status_code == 400
            assert runs.get(run.run_id).to_dict() == original
            assert queue.claim("unexpected", lease_seconds=30, run_id=run.run_id) is None
            return
        accepted = client.post(path, json=answer)
        assert accepted.status_code == 202, accepted.text
        _assert_answer_receipt(accepted, run.run_id, answer["step_id"])
        assert client.post(path, json=answer).status_code == 400
        reopened = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
        queued = reopened.get(run.run_id)
        assert queued.steps[1].params["file_paths"] == ids
        context = queued.metadata["runtime_context"]
        assert context["attachment_upload_ids"] == ids
        assert context["_clarification_workbook_digests"] == dict(
            zip(ids, [sha256(raw).hexdigest() for raw in data], strict=True)
        )
        if scenario == "after_queue":
            changed = _workbook("replacement")
            with actor.factory.begin() as db:
                row = db.get(EltUpload, ids[1])
                replacement = Path(row.storage_path).with_suffix(".new")
                replacement.write_bytes(changed)
                replacement.replace(row.storage_path)
                row.sha256 = sha256(changed).hexdigest()
                row.size_bytes = len(changed)
        worker = "original-join"
        claim = queue.claim(worker, lease_seconds=60, run_id=run.run_id)
        assert claim and claim.execution_count == 1
        AgentTaskDispatcher(run_repository=reopened, execution_repository=queue)._execute_claim(
            claim, worker
        )
        settled = reopened.get(run.run_id)
        assert queue.claim(worker, lease_seconds=30, run_id=run.run_id) is None
        output = settled.steps[1].output
        if scenario == "after_queue":
            assert settled.status != "completed"
            assert output["error_code"] == "spreadsheet_access_denied"
        else:
            assert settled.status == "completed", (settled.error, output)
            assert output["row_count"] == 1
            assert output["columns"] == ["order", "amount", "receipt"]
