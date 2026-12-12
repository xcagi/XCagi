"""HTTP/approval/ELT/SQL/download contracts with real, isolated SQLite effects.

The workbook is synthetic and ELT's existing deterministic fixture is used. These
tests measure module contracts, not model quality or production acceptance.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.application.agent_orchestrator.artifact_files import artifact_path
from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_dispatcher import stop_agent_task_dispatcher
from app.application.agent_orchestrator.task_execution_repository import (
    set_task_execution_repository_for_tests,
)
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.db.models.elt import EltRun, EltRunRow
from app.db.models.task_lifecycle import TaskLifecycleRecord
from app.infrastructure.tenant_scope import tenant_scope
from tests.test_application.test_core_execution_reliability import (
    _approval_id,
    _client,
    _models,
    _post_task,
    _product_models,
    _task_body,
)
from tests.test_application.test_core_execution_reliability import (
    _reset_agent_repositories as _reset_agent_repositories,
)


@pytest.fixture
def contract_client(tmp_path, monkeypatch):
    env = _client(tmp_path, monkeypatch)
    try:
        yield env
    finally:
        stop_agent_task_dispatcher(timeout=5)
        env["client"].close()
        env["engine"].dispose()


def _completed(env, task_id):
    created = _post_task(env, task_id, _models("BOUND")[:2])
    approved = env["client"].post(
        f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "同意"}
    )
    assert approved.status_code == 200 and approved.json()["success"] is True, approved.text
    run = env["runs"].get(created["data"]["run_id"])
    assert run.status == "completed" and len(run.artifacts) == 1
    return created, run


def _reopen(env):
    """Drop repository objects and pooled connections, retaining only the SQL file."""
    stop_agent_task_dispatcher(timeout=5)
    env["engine"].dispose()
    env["runs"] = SQLAlchemyAgentRunRepository(session_factory=env["factory"], auto_create=False)
    env["queue"] = SQLAlchemyTaskExecutionRepository(
        session_factory=env["factory"], auto_create=False
    )
    set_agent_run_repository_for_tests(env["runs"])
    set_task_execution_repository_for_tests(env["queue"])


@pytest.mark.parametrize("status", ["succeeded", "timed_out"])
def test_late_approval_rejection_preserves_a_canonical_terminal_run(contract_client, status):
    from app.application.agent_orchestrator.cross_module_chain import reject_cross_module_task
    from app.application.agent_orchestrator.run_models import AgentRun

    env = contract_client
    run = AgentRun(str(env["user_id"]), "原任务已结束", status=status)
    run.metadata["runtime_context"] = {"tenant_id": "1", "task_id": f"terminal-{status}"}
    env["runs"].save(run)
    before = env["runs"].get(run.run_id).to_dict()
    result = reject_cross_module_task(run.run_id, "迟到的审批拒绝")
    assert result.to_dict() == before
    assert env["runs"].get(run.run_id).to_dict() == before
    assert env["queue"].get(run.run_id) is None


def test_committed_import_binds_elt_rows_queue_http_and_download(contract_client, monkeypatch):
    from app.application.agent_orchestrator import cross_module_chain as chain
    from app.application.agent_orchestrator.business_write_guard import capture_worker_claim
    from app.db.models.agent import AgentRunRecord

    env = contract_client
    task_id = "contract-bound-import"
    import_products = chain.import_products
    writes = []

    def import_after_durable_start(db, rows):
        claim = capture_worker_claim()
        assert claim is not None
        assert db.get(AgentRunRecord, claim[0]).status == "running"
        writes.append(claim[0])
        return import_products(db, rows)

    monkeypatch.setattr(chain, "import_products", import_after_durable_start)
    created, original = _completed(env, task_id)
    checkpoint = original.metadata["runtime_context"]["cross_module_checkpoint"]
    _reopen(env)
    run = env["runs"].get(original.run_id)
    assert run.to_dict() == original.to_dict()
    starts = [event for event in run.events if event.event_type == "run.started"]
    assert len(starts) == 1 and starts[0].data["execution_count"] == 1
    execution = env["queue"].get(run.run_id)
    assert (execution.task_id, execution.user_id, execution.tenant_id) == (
        task_id,
        str(env["user_id"]),
        "1",
    )
    assert execution.state == "succeeded" and execution.execution_count == 1
    with env["factory"]() as db, tenant_scope(1):
        preview = db.get(EltRun, _task_body(env, task_id)["params"]["run_id"])
        elt_receipt = json.loads(preview.receipt_json)
        assert preview.status == "completed" and preview.executed_rows == 2
        assert elt_receipt["cross_module_run_id"] == run.run_id
        assert elt_receipt["rows_written"] is True and elt_receipt["executed_rows"] == 2
        rows = db.query(EltRunRow).filter_by(run_id=preview.id).order_by(EltRunRow.id).all()
        assert len(rows) == 2 and all(row.execution_status == "success" for row in rows)
        products = db.query(env["product_model"]).order_by(env["product_model"].id).all()
        assert {int(row.match_ref) for row in rows} == {row.id for row in products}
        ledger = db.get(TaskLifecycleRecord, ("cross_module_import", "1", run.run_id))
        delivery = json.loads(ledger.body_json)["delivery"]
        assert delivery["binding"] == {
            "tenant_id": "1",
            "user_id": str(env["user_id"]),
            "task_id": task_id,
            "run_id": run.run_id,
        }
        assert delivery["fingerprint"] == checkpoint["approval_fingerprint"]
        assert {int(item["match_ref"]) for item in delivery["written"]} == {
            row.id for row in products
        }
    replay = env["client"].post("/api/agent/tasks", json=_task_body(env, task_id))
    assert replay.status_code == 200 and replay.json()["idempotent_replay"] is True
    body = replay.json()
    assert body["request_digest"] == checkpoint["approval_fingerprint"]
    assert body["business_result_ref"]["run_id"] == run.run_id
    assert body["data"]["stored_count"] == 2
    artifact = run.artifacts[0]
    downloaded = env["client"].get(artifact.uri)
    assert downloaded.status_code == 200
    digest = hashlib.sha256(downloaded.content).hexdigest()
    assert digest == artifact.metadata["sha256"] == checkpoint["result_sha256"]
    assert downloaded.headers["X-Artifact-SHA256"] == digest
    assert int(downloaded.headers["X-Artifact-Size"]) == len(downloaded.content)
    assert downloaded.headers["Cache-Control"] == "private, no-store"
    workbook = load_workbook(BytesIO(downloaded.content), data_only=True)
    try:
        downloaded_models = [
            row[1] for row in workbook.worksheets[0].iter_rows(min_row=2, values_only=True)
        ]
    finally:
        workbook.close()
    assert downloaded_models == _product_models(env) == ["BOUND-1", "BOUND-2"]
    assert env["queue"].get(run.run_id).to_dict() == execution.to_dict()
    with env["factory"]() as db:
        assert db.query(env["approval_model"]).count() == 1
        assert db.get(env["approval_model"], _approval_id(created)).status == "approved"
    assert writes == [original.run_id]


@pytest.mark.parametrize("fault", ["deleted", "corrupted"])
def test_download_fault_does_not_reexecute_committed_import(contract_client, fault):
    env = contract_client
    task_id = "contract-file-fault"
    _created, run = _completed(env, task_id)
    artifact = run.artifacts[0]
    assert env["client"].get(artifact.uri).status_code == 200
    baseline = env["client"].post("/api/agent/tasks", json=_task_body(env, task_id)).json()
    execution = env["queue"].get(run.run_id).to_dict()
    path = artifact_path(run.run_id, artifact.artifact_id)
    if fault == "deleted":
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b"contract-corruption")
    _reopen(env)
    unavailable = env["client"].get(artifact.uri)
    assert unavailable.status_code == 410 and unavailable.json()["success"] is False
    assert "X-Artifact-SHA256" not in unavailable.headers
    # Read failure is a delivery failure; it does not erase or replay the effect.
    replay = env["client"].post("/api/agent/tasks", json=_task_body(env, task_id))
    assert replay.status_code == 200 and replay.json() == baseline
    assert env["runs"].get(run.run_id).to_dict() == run.to_dict()
    assert env["queue"].get(run.run_id).to_dict() == execution
    assert _product_models(env) == ["BOUND-1", "BOUND-2"]


@pytest.mark.parametrize("tenant", [1, 2], ids=["other-account", "other-tenant"])
def test_import_receipt_and_download_keep_original_scope(contract_client, tenant):
    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.utils.time import utc_now_naive

    env = contract_client
    _created, run = _completed(env, "contract-scope")
    artifact = run.artifacts[0]
    execution = env["queue"].get(run.run_id).to_dict()
    sid = f"contract-foreign-{tenant}"
    with env["factory"].begin() as db, tenant_scope(tenant):
        user = User(
            username=sid,
            password="not-a-secret",
            display_name=sid,
            role="admin",
            is_active=True,
            tenant_id=tenant,
            tier="enterprise",
        )
        db.add(user)
        db.flush()
        db.add(
            UserSession(
                session_id=sid,
                user_id=user.id,
                tenant_id=tenant,
                account_kind="enterprise",
                expires_at=utc_now_naive() + timedelta(days=1),
            )
        )
    env["client"].cookies.set("session_id", sid)
    snapshot = env["client"].get("/api/agent/tasks/contract-scope/snapshot")
    assert snapshot.status_code == 404
    assert run.run_id not in snapshot.text
    for endpoint in (f"/api/agent/runs/{run.run_id}", artifact.uri):
        denied = env["client"].get(endpoint)
        assert denied.status_code == 403 and denied.json()["success"] is False
        assert artifact.metadata["sha256"] not in denied.text
        assert "BOUND-1" not in denied.text
    assert env["runs"].get(run.run_id).to_dict() == run.to_dict()
    assert env["queue"].get(run.run_id).to_dict() == execution
    assert _product_models(env) == ["BOUND-1", "BOUND-2"]
    env["client"].cookies.set("session_id", "sid-reliability")
    assert env["client"].get(artifact.uri).status_code == 200


def test_approval_handoff_rechecks_permission_before_first_elt_write(contract_client, monkeypatch):
    from app.application.agent_orchestrator import cross_module_execution as execution
    from app.db.models.permission import Role

    env = contract_client
    task_id = "contract-revoked-at-dispatch"
    created = _post_task(env, task_id, _models("REVOKED")[:2])
    run_id = created["data"]["run_id"]
    injected = []

    def revoke_at_first_effect(point):
        if point != "crash_before_import":
            return
        current = env["queue"].get(run_id)
        assert current.state == "running" and current.execution_count == 1
        assert env["runs"].get(run_id).status == "running"
        assert _product_models(env) == []
        with env["factory"].begin() as db:
            role = db.query(Role).filter_by(name="admin").one()
            role.permissions = [
                permission for permission in role.permissions if permission.code != "product.edit"
            ]
        injected.append(run_id)

    monkeypatch.setattr(execution, "raise_if_tx_fault", revoke_at_first_effect)
    approved = env["client"].post(
        f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "同意"}
    )
    assert approved.status_code == 409 and approved.json()["success"] is False, approved.text
    assert injected == [run_id]
    assert _product_models(env) == []
    current = env["queue"].get(run_id)
    assert current.state == "failed" and current.last_error_code == "invalid_approved_input"
    assert current.execution_count == 1
    assert env["queue"].claim("late-worker", lease_seconds=30, run_id=run_id) is None
    public = env["client"].get(f"/api/agent/tasks/{task_id}")
    assert public.status_code == 200 and public.json()["data"]["status"] == "failed"
    with env["factory"]() as db:
        preview = db.get(EltRun, _task_body(env, task_id)["params"]["run_id"])
        assert preview.status == "preview_ready" and preview.executed_rows == 0
        assert not json.loads(preview.receipt_json).get("rows_written")
        assert db.get(TaskLifecycleRecord, ("cross_module_import", "1", run_id)) is None


@pytest.mark.parametrize("fault", ["run_changed", "lease_replaced"])
def test_cross_module_requires_original_claim_and_running_cas_before_first_effect(
    contract_client, monkeypatch, fault
):
    from app.application.agent_orchestrator.worker_repository import (
        ClaimedRunRepository,
        WorkerLeaseLost,
    )
    from app.db.models.agent import AgentTaskExecutionRecord

    env = contract_client
    created = _post_task(env, "contract-start-fence", _models("FENCED")[:2])
    run_id = created["data"]["run_id"]
    save = ClaimedRunRepository.save_if_unchanged
    injected = []

    def change_before_start(repository, candidate, previous):
        if (
            candidate.run_id == run_id
            and previous.status == "queued"
            and candidate.status == "running"
        ):
            assert _product_models(env) == []
            if fault == "run_changed":
                concurrent = env["runs"].get(run_id)
                concurrent.add_event("test.concurrent_observation", "same original run changed")
                env["runs"].save(concurrent)
            else:
                with env["factory"].begin() as db:
                    db.query(AgentTaskExecutionRecord).filter_by(run_id=run_id).update(
                        {"lease_expires_at": "2000-01-01T00:00:00+00:00"}
                    )
                replacement = env["queue"].claim(
                    "replacement-worker", lease_seconds=60, run_id=run_id
                )
                assert replacement is not None and replacement.execution_count == 2
            injected.append(run_id)
        return save(repository, candidate, previous)

    monkeypatch.setattr(ClaimedRunRepository, "save_if_unchanged", change_before_start)
    with pytest.raises(WorkerLeaseLost):
        env["client"].post(
            f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "同意"}
        )
    assert injected == [run_id] and _product_models(env) == []
    original = env["runs"].get(run_id)
    assert original.status == "queued"
    assert not any(event.event_type == "run.started" for event in original.events)
    with env["factory"]() as db:
        preview = db.get(EltRun, _task_body(env, "contract-start-fence")["params"]["run_id"])
        assert preview.status == "preview_ready" and preview.executed_rows == 0
        assert db.get(TaskLifecycleRecord, ("cross_module_import", "1", run_id)) is None


def test_approval_dispatch_failure_rolls_back_run_and_original_queue(contract_client, monkeypatch):
    from app.application.agent_orchestrator.cross_module_chain import resume_cross_module_http
    from app.application.workflow.approval_persistence import load_workflow_snapshot_for_execution

    env = contract_client
    created = _post_task(env, "release-fault", _models("RELEASE")[:2])
    run = env["runs"].get(created["data"]["run_id"])
    number = run.metadata["approval_request_id"]
    with tenant_scope(1):
        workflow = load_workflow_snapshot_for_execution(number)
        assert workflow is not None
        enqueue = env["queue"].enqueue_in_session

        def fail_after_queue_write(db, *args, **kwargs):
            enqueue(db, *args, **kwargs)
            db.flush()
            raise ValueError("interrupted approval dispatch")

        with monkeypatch.context() as patch:
            patch.setattr(env["queue"], "enqueue_in_session", fail_after_queue_write)
            failed = env["client"].post(
                f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "同意"}
            )
        assert failed.status_code == 409, failed.text
        _reopen(env)
        with env["factory"]() as db:
            original = db.get(env["approval_model"], _approval_id(created))
            assert original.status == "pending"
            assert "agent_execution_claim" not in json.loads(original.business_data)
        assert not resume_cross_module_http(workflow, request_id=number, loaded_from_storage=True)[
            "success"
        ]
        assert env["runs"].get(run.run_id).to_dict() == run.to_dict()
        assert env["queue"].get(run.run_id).state == "waiting_approval"
        assert _product_models(env) == []
        approved = env["client"].post(
            f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "同意"}
        )
        assert approved.status_code == 200 and approved.json()["success"] is True
        assert env["queue"].get(run.run_id).execution_count == 1
        assert len(_product_models(env)) == 2


def test_original_rejection_repairs_run_and_queue_after_rollback(contract_client, monkeypatch):
    from app.application.agent_orchestrator.cross_module_chain import project_rejected_approval

    env = contract_client
    created = _post_task(env, "reject-fault", _models("REJECT")[:2])
    run = env["runs"].get(created["data"]["run_id"])
    with env["factory"].begin() as db:
        original = db.get(env["approval_model"], _approval_id(created))
        original.status = "rejected"
        original.rejection_reason = "保留原始拒绝决定"
    with monkeypatch.context() as patch:
        patch.setattr(env["runs"], "save_if_unchanged_in_session", lambda *args: False)
        assert project_rejected_approval(run).status == "waiting_user"
    assert env["queue"].get(run.run_id).state == "waiting_approval"
    _reopen(env)
    rejected = project_rejected_approval(env["runs"].get(run.run_id))
    assert rejected.status == "rejected" and rejected.error == "保留原始拒绝决定"
    assert env["queue"].get(run.run_id).state == "rejected"
    assert project_rejected_approval(rejected).to_dict() == rejected.to_dict()
    assert _product_models(env) == []


def test_expired_import_approval_closes_the_original_workspace_row(contract_client, monkeypatch):
    env = contract_client
    created = _post_task(env, "expired-import", _models("EXPIRE")[:2])
    run_id = created["data"]["run_id"]
    monkeypatch.setattr(env["queue"], "_approval_timeout_seconds", 0.000001)
    response = env["client"].post(
        f"/api/approval/requests/{_approval_id(created)}/approve", json={"opinion": "超时后提交"}
    )
    assert response.status_code == 409 and response.json()["success"] is False
    _reopen(env)
    with env["factory"]() as db:
        row = db.get(env["approval_model"], _approval_id(created))
        assert (row.status, row.rejection_reason) == ("rejected", "approval_timeout")
        assert "agent_execution_claim" not in json.loads(row.business_data)
    assert env["queue"].get(run_id).last_error_code == "approval_timeout"


@pytest.mark.parametrize(
    "damage", ["queue_failure", "policy_denied", "auth_changes", "worker_claim", "cancel_requested"]
)
def test_initial_import_registration_rolls_back_and_recovers_original_run(
    contract_client, monkeypatch, damage
):
    from app.application.workflow.risk_gate import HybridRiskGate
    from app.db.models.agent import AgentRunRecord
    from app.domain.autonomy.risk_types import RiskDecision

    env = contract_client
    body = _task_body(env, "registration-fault")
    endpoint = "/api/agent/tasks"

    with monkeypatch.context() as fault:
        if damage == "policy_denied":
            fault.setattr(
                HybridRiskGate,
                "evaluate",
                lambda *args, **kwargs: RiskDecision(
                    requires_confirmation=False,
                    reason="denied by enterprise review",
                    denied_nodes=["write"],
                ),
            )
        else:
            write = env["queue"].enqueue_waiting_approval_in_session

            def rollback_after_queue(db, *args, **kwargs):
                write(db, *args, **kwargs)
                db.flush()
                raise OSError("queue failed after flush")

            fault.setattr(env["queue"], "enqueue_waiting_approval_in_session", rollback_after_queue)
        rejected = env["client"].post(endpoint, json=body)
        assert rejected.status_code == 400, rejected.text
        with env["factory"]() as db:
            run_id = db.query(AgentRunRecord).one().run_id
            assert db.query(env["approval_model"]).count() == 0
        run = env["runs"].get(run_id)
        assert not run.metadata.get("approval_request_id")
        assert env["queue"].get(run_id) is None
        assert _product_models(env) == []
        assert not env["client"].get(f"/api/agent/runs/{run_id}").json().get("approval")
    _reopen(env)
    if damage in {"worker_claim", "cancel_requested", "auth_changes"}:
        if damage == "worker_claim":
            env["queue"].enqueue(run)
            receipt = env["queue"].claim("original-worker", lease_seconds=60, run_id=run_id)
        elif damage == "cancel_requested":
            command = env["runs"].request_task_control(run_id, "cancel", requested_by=run.user_id)
        else:
            from app.db.models.permission import Role

            with env["factory"].begin() as db:
                role = db.query(Role).filter_by(name="admin").one()
                role.permissions = [p for p in role.permissions if p.code != "elt.execute"]
        before = env["runs"].get(run_id).to_dict()
        denied = env["client"].post(endpoint, json=body)
        assert 400 <= denied.status_code < 500, denied.text
        assert env["runs"].get(run_id).to_dict() == before
        if damage == "worker_claim":
            assert env["queue"].get(run_id).to_dict() == receipt.to_dict()
        if damage == "cancel_requested":
            assert env["runs"].latest_task_control(run_id).to_dict() == command.to_dict()
        with env["factory"]() as db:
            assert db.query(env["approval_model"]).count() == 0
        return
    recovered = env["client"].post(endpoint, json=body)
    assert recovered.status_code == 202, recovered.json().get("message")
    assert recovered.json()["data"]["run_id"] == run_id
    assert recovered.json()["deduplicated"] is True
    assert env["queue"].get(run_id).state == "waiting_approval"
    assert env["queue"].claim("other-worker", lease_seconds=60, run_id=run_id) is None
    accepted_id = _approval_id(recovered.json())
    assert _approval_id(env["client"].post(endpoint, json=body).json()) == accepted_id
    with env["factory"]() as db:
        assert db.query(env["approval_model"]).count() == 1
    assert _product_models(env) == []


@pytest.mark.parametrize("orphan", ["before_run", "before_queue", "rejected", "damaged_artifact"])
def test_registration_reopens_historical_approval_and_artifact(
    contract_client, monkeypatch, orphan
):
    from pathlib import Path

    from app.application.agent_orchestrator import cross_module_chain
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord

    env = contract_client
    body = _task_body(env, "historical-import-registration")
    original = cross_module_chain.begin_cross_module_http
    original_ledger = {}

    def keep_admission(orchestrator, run, **kwargs):
        with env["factory"]() as db:
            row = db.get(AgentRunRecord, run.run_id)
            original_ledger.update(status=row.status, payload_json=row.payload_json)
        return original(orchestrator, run, **kwargs)

    monkeypatch.setattr(cross_module_chain, "begin_cross_module_http", keep_admission)
    created = env["client"].post("/api/agent/tasks", json=body)
    assert created.status_code == 202, created.text
    run_id = created.json()["data"]["run_id"]
    approval_id = _approval_id(created.json())
    run = env["runs"].get(run_id)
    checkpoint = run.metadata["runtime_context"]["cross_module_checkpoint"]
    artifact = Path(checkpoint["result_path"])
    if orphan == "damaged_artifact":
        artifact.write_bytes(b"damaged historical artifact")
    artifact_bytes = artifact.read_bytes()
    with env["factory"].begin() as db:
        # Recreate the old commit boundary without changing the original approval row.
        db.delete(db.get(AgentTaskExecutionRecord, run_id))
        db.delete(db.get(TaskLifecycleRecord, ("agent", "1", run_id)))
        if orphan != "before_queue":
            row = db.get(AgentRunRecord, run_id)
            row.status, row.payload_json = (
                original_ledger["status"],
                original_ledger["payload_json"],
            )
        if orphan == "rejected":
            db.get(env["approval_model"], approval_id).status = "rejected"
    _reopen(env)
    resumed = env["client"].post("/api/agent/tasks", json=body)
    if orphan in {"rejected", "damaged_artifact"}:
        assert resumed.status_code == 400, resumed.text
        assert env["queue"].get(run_id) is None
    else:
        assert resumed.status_code == 202, resumed.json().get("message")
        assert _approval_id(resumed.json()) == approval_id
        recovered = env["runs"].get(run_id)
        assert recovered.metadata["approval_request_id"] == run.metadata["approval_request_id"]
        assert recovered.metadata["runtime_context"]["cross_module_checkpoint"] == checkpoint
        assert env["queue"].get(run_id).state == "waiting_approval"
    assert artifact.read_bytes() == artifact_bytes
    with env["factory"]() as db:
        assert db.query(env["approval_model"]).count() == 1
    assert _product_models(env) == []


def test_snapshot_only_preserves_original_run_and_queue_before_repair(contract_client):
    env = contract_client
    created = _post_task(env, "snapshot-reject", _models("SNAP")[:2])
    run_id = created["data"]["run_id"]
    with env["factory"].begin() as db:
        approval = db.get(env["approval_model"], _approval_id(created))
        approval.status = "rejected"
        approval.rejection_reason = "保留审批原件"
    _reopen(env)
    run = env["runs"].get(run_id).to_dict()
    queued = env["queue"].get(run_id).to_dict()
    assert run["status"] == "waiting_user"
    assert queued["state"] == "waiting_approval"
    path = "/api/agent/tasks/snapshot-reject"
    for _ in range(2):
        response = env["client"].get(path + "/snapshot")
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        assert env["runs"].get(run_id).to_dict() == run
        assert env["queue"].get(run_id).to_dict() == queued
        data = response.json()["data"]
        assert data["snapshot_only"] is True
        assert data["active_run"]["run_id"] == run_id
        assert data["execution"]["state"] == "waiting_approval"
        assert data["capabilities"] == {}
    assert env["client"].get("/api/agent/tasks/missing/snapshot").status_code == 404
    assert env["runs"].get(run_id).to_dict() == run
    repaired = env["client"].get(path)
    assert repaired.status_code == 200
    assert repaired.json()["data"]["status"] == "rejected"
    assert env["queue"].get(run_id).state == "rejected"
    assert _product_models(env) == []
