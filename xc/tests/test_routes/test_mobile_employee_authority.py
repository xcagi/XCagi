"""Authenticated adapters retain real session authority through local execution."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_routes.test_im_group_employee_authority import group_entry as group_entry


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "operator"])
async def test_mobile_route_denies_host_employee_before_agent(trusted_actor, monkeypatch, role):
    from app.application.employee_runtime.agent import EmployeeAgent
    from app.fastapi_routes.mobile_extensions.backends import execute_employee
    from app.fastapi_routes.mobile_extensions.routes_employee_chat import (
        EmployeeChatRoutes,
        EmployeeChatRoutesPorts,
    )

    actor = trusted_actor(role=role)
    run = MagicMock(side_effect=AssertionError("host employee must not execute"))
    monkeypatch.setattr(EmployeeAgent, "run", run)
    observed = []

    def execute(*args, **kwargs):
        result = execute_employee(*args, **kwargs)
        observed.append(result)
        return result

    routes = EmployeeChatRoutes(
        EmployeeChatRoutesPorts(
            extract_employee_failure_text=lambda r: "",
            chunk_employee_reply=lambda s: [s],
            extract_employee_reply_text=lambda r: json.dumps(r),
            sse_line=lambda p: json.dumps(p).encode(),
            execute_employee=execute,
        ),
        lambda: None,
    )
    response = await routes.mobile_employee_chat_stream(
        "artifact-generator",
        actor.request,
        SimpleNamespace(id=actor.user_id),
        {"message": "host operation", "role": "admin", "runtime_context": {"role": "admin"}},
    )
    async for _ in response.body_iterator:
        pass
    assert observed[0]["error_code"] == "employee_host_admin_required"
    run.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_user", [False, True])
async def test_group_post_binds_request_not_body(trusted_actor, group_entry, wrong_user):
    from app.fastapi_routes.mobile_extensions.models import AiGroupMessageBody
    from app.fastapi_routes.mobile_extensions.routes_ai_groups import GroupRoutes, GroupRoutesPorts
    from app.infrastructure.tenant_scope import tenant_scope

    actor = trusted_actor(role="user")
    entry = group_entry(actor)
    routes = GroupRoutes(
        GroupRoutesPorts(
            mobile_request_user_id=lambda r, u: actor.user_id,
            mobile_session_meta=lambda r: {},
            require_mobile_admin_or_enterprise=lambda r, u: (u, None),
            ai_group_service=entry.service,
            mobile_group_mode=lambda r: "enterprise",
            mobile_group_uid=lambda r, u: actor.user_id + int(wrong_user),
        ),
        lambda: None,
    )
    result = await routes.mobile_ai_group_post(
        actor.request,
        entry.group["id"],
        AiGroupMessageBody(
            message="核验原任务",
            dispatch=True,
            mentions=[entry.employee_id],
            context={"_actor_authorization": {"role": "admin"}, "user_id": 99999},
        ),
        SimpleNamespace(id=actor.user_id),
    )
    with tenant_scope(actor.tenant_id):
        runs = entry.repo.list_recent()
    if wrong_user:
        assert result.status_code >= 400 and not runs
    else:
        assert result["success"], result
        [report] = result["data"]["work_orders"]
        assert report["employee_id"] == entry.employee_id
        [run] = runs
        assert run.status == "queued" and not run.tool_calls
        assert (
            run.metadata["runtime_context"]["_actor_authorization"]
            == actor.context["_actor_authorization"]
        )
        assert run.user_id == str(actor.user_id)


@pytest.fixture
def installed_reader(trusted_actor, monkeypatch, tmp_path):
    from contextlib import contextmanager
    from io import BytesIO

    from app.application.agent_orchestrator import SQLAlchemyAgentRunRepository
    from app.application.elt.service import get_elt_service
    from app.application.employee_runtime.agent import EmployeeAgent
    from app.infrastructure.tenant_scope import tenant_scope
    from app.request_active_mod_ctx import set_request_active_mod_id

    set_request_active_mod_id(None)
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", "group-office-reader-test-secret")
    monkeypatch.delenv("XCAGI_MOD_ISOLATED_DATABASES", raising=False)
    owner, other = trusted_actor(), trusted_actor()
    repository = SQLAlchemyAgentRunRepository(session_factory=owner.factory)
    repository._ensure_schema()
    for module in ("orchestrator", "run_repository"):
        monkeypatch.setattr(
            f"app.application.agent_orchestrator.{module}.get_agent_run_repository",
            lambda: SQLAlchemyAgentRunRepository(session_factory=owner.factory, auto_create=False),
        )
    with tenant_scope(owner.tenant_id), owner.factory.begin() as db:
        upload = get_elt_service().save_upload(
            db,
            owner_user_id=owner.user_id,
            file_name="orders.csv",
            content_type="text/csv",
            stream=BytesIO(b"amount\n20\n"),
        )

    @contextmanager
    def same_database():
        db = owner.factory()
        try:
            yield db
            db.commit()
        finally:
            db.close()

    monkeypatch.setattr(
        "app.application.tools.workflow_spreadsheet_scope.get_db",
        same_database,
    )
    seen = []
    original_run = EmployeeAgent.run

    def run(self, task, payload, **kwargs):
        from pathlib import Path

        seen.append((Path(payload["file_path"]).read_bytes(), dict(kwargs["runtime_context"])))
        return original_run(self, task, payload, **kwargs)

    monkeypatch.setattr(EmployeeAgent, "run", run)
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.mod_sdk.mods_bus import import_mod_backend_py

    employee = "csv-full-read-employee"
    root = Path(__file__).resolve().parents[2] / "mods" / "_employees" / employee
    app = FastAPI()
    import_mod_backend_py(str(root), employee, "blueprints").register_fastapi_routes(app, employee)
    params = {"upload_id": upload["upload_id"], "task": "read"}
    endpoint = f"/api/mod/{employee}/employees/{employee}/run"
    with TestClient(app) as client:

        def execute(actor=owner, **changes):
            response = client.post(
                endpoint,
                headers={**actor.headers, "Idempotency-Key": "original-upload"},
                json={**params, **changes},
            )
            return response.json()

        yield SimpleNamespace(
            owner=owner,
            other=other,
            repository=repository,
            execute=execute,
            seen=seen,
            params=params,
        )


def test_installed_office_upload_requires_actual_owner(installed_reader):
    import hashlib

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.agent_orchestrator.artifact_files import read_verified_run_file
    from app.application.agent_orchestrator.business_action_ledger import canonical_hash
    from app.fastapi_routes.domains.agent.artifact_routes import download_agent_artifact
    from app.infrastructure.tenant_scope import tenant_scope

    case = installed_reader
    app = FastAPI()
    app.add_api_route(
        "/api/agent/runs/{run_id}/artifacts/{artifact_id}",
        download_agent_artifact,
        methods=["GET"],
    )
    for actor, allowed in ((case.owner, True), (case.other, False)):
        result = case.execute(actor)
        assert result["success"] is allowed, result
        if not allowed:
            assert result["error_code"] == "employee_file_access_denied"
            continue
        with tenant_scope(actor.tenant_id):
            stored = case.repository.get(result["run_id"])
            assert stored is not None and stored.status == "completed"
            [call] = stored.tool_calls
            [receipt] = result["artifacts"]
            assert receipt["uri"] == (
                f"/api/agent/runs/{stored.run_id}/artifacts/{receipt['artifact_id']}"
            )
            expected = {
                "run_id": stored.run_id,
                "owner_user_id": str(actor.user_id),
                "tenant_id": str(actor.tenant_id),
                "step_id": call.step_id,
                "node_id": call.node_id,
                "call_id": call.call_id,
                "params_sha256": canonical_hash(call.params),
            }
            assert {key: receipt["metadata"][key] for key in expected} == expected
            parsed = json.loads(read_verified_run_file(stored.run_id, receipt))
            assert parsed["rows"] == [{"amount": "20"}] and parsed["row_count"] == 1
            with TestClient(app) as client:
                downloaded = client.get(receipt["uri"], headers=actor.headers)
                assert downloaded.status_code == 200, downloaded.text
                assert downloaded.json() == parsed
                assert (
                    hashlib.sha256(downloaded.content).hexdigest() == receipt["metadata"]["sha256"]
                )
                assert client.get(receipt["uri"], headers=case.other.headers).status_code == 403
            saved_context = stored.metadata["runtime_context"]
            assert saved_context["_actor_authorization"] == actor.context["_actor_authorization"]
            assert saved_context["source"] == "employee_pack"
            assert stored.steps[0].params["employee_id"] == "csv-full-read-employee"
            replay = case.execute(actor)
            assert replay["success"] and replay["deduplicated"]
            assert replay["run_id"] == result["run_id"] and replay["artifacts"] == [receipt]
            reopened = case.repository.get(result["run_id"])
            assert reopened is not None
            assert [item.artifact_id for item in reopened.artifacts] == [receipt["artifact_id"]]
    assert [raw for raw, _ in case.seen] == [b"amount\n20\n"]


def test_installed_reader_rejects_changed_input_and_revoked_session(installed_reader):
    from app.db.models.user import Session

    case = installed_reader
    original = case.execute()
    changed = case.execute(upload_id="different-upload")
    assert original["success"] is True
    assert changed["success"] is False
    assert changed["error_code"] == "task_idempotency_conflict"
    with case.owner.factory.begin() as db:
        db.delete(db.get(Session, case.owner.session_row_id))
    revoked = case.execute()
    assert revoked.get("detail"), revoked
    assert len(case.seen) == 1


def test_original_group_reader_receipt_survives_adapter_retirement(installed_reader):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application.admin_control.employee_run import (
        EmployeeWork,
        execute_admitted_employee,
        read_employee_receipt,
    )
    from app.application.agent_orchestrator.business_action_ledger import canonical_hash
    from app.fastapi_routes.domains.agent.agent_routes import get_agent_run
    from app.infrastructure.tenant_scope import tenant_scope

    case = installed_reader
    identity = {"group_id": "old-group", "work_order_id": "original-office-order"}
    employee = "csv-full-read-employee"
    key = "ai_group_reader_" + canonical_hash([identity, employee])
    context = {**case.owner.context, **identity}
    work = EmployeeWork(
        employee,
        "read",
        {**case.params, **identity},
        case.owner.user_id,
        case.owner.tenant_id,
        case.owner.session_id,
        context["workspace_root"],
        key,
        context,
    )
    with tenant_scope(case.owner.tenant_id):
        first = execute_admitted_employee(
            work,
            lambda _work: {"success": True, "summary": "已归档的原回执"},
            source="ai_group_chat",
        )
        assert first["success"]
        before = case.repository.get(first["run_id"]).to_dict()
    client = FastAPI()
    client.add_api_route(
        "/api/agent/runs/{run_id}", get_agent_run, methods=["GET"], response_model=None
    )
    with TestClient(client) as http, tenant_scope(case.owner.tenant_id):
        response = http.get("/api/agent/runs/" + first["run_id"], headers=case.owner.headers)
        assert response.status_code == 200 and first["run_id"] in response.text
        assert (
            http.get("/api/agent/runs/" + first["run_id"], headers=case.other.headers).status_code
            == 403
        )
        replay = read_employee_receipt(employee, key, context)
        assert replay["success"] and replay["deduplicated"] and replay["run_id"] == first["run_id"]
        assert case.repository.get(first["run_id"]).to_dict() == before


@pytest.mark.parametrize("interruption", ["cancelled", "unknown"])
def test_installed_reader_replay_does_not_repeat_cancelled_or_unknown_call(
    installed_reader, monkeypatch, interruption
):
    from app.application.admin_control import employee_run
    from app.application.employee_runtime import executor

    case = installed_reader
    if interruption == "cancelled":
        publish = employee_run.publish_task_run

        def cancel_after_admission(**kwargs):
            publication = publish(**kwargs)
            if not publication.deduplicated:
                kwargs["orchestrator"].cancel_run(publication.run.run_id, requested_by="user")
            return publication

        monkeypatch.setattr(employee_run, "publish_task_run", cancel_after_admission)
    else:
        execute = executor.execute_employee_task_local

        def lose_response(*args, **kwargs):
            result = execute(*args, **kwargs)
            assert result["success"] and result["artifacts"]
            raise RuntimeError("reader output published; caller response interrupted")

        monkeypatch.setattr(executor, "execute_employee_task_local", lose_response)
    first, replay = case.execute(), case.execute()
    assert first["success"] is replay["success"] is False
    assert first["execution_state"] == replay["execution_state"] == interruption
    assert first["run_id"] == replay["run_id"] and replay["deduplicated"] is True
    assert first["retryable"] is replay["retryable"] is False
    assert len(case.seen) == (0 if interruption == "cancelled" else 1)


@pytest.mark.parametrize("drift", ["owner", "call", "uri", "bytes"])
def test_admission_does_not_register_an_invalid_published_file(
    installed_reader, monkeypatch, drift
):
    from app.application.agent_orchestrator.artifact_files import artifact_path
    from app.application.employee_runtime import executor
    from app.infrastructure.tenant_scope import tenant_scope

    case = installed_reader
    execute = executor.execute_employee_task_local

    def corrupt_receipt_after_real_publication(*args, **kwargs):
        result = execute(*args, **kwargs)
        assert result["success"] is True
        [receipt] = result["artifacts"]
        if drift == "owner":
            receipt["metadata"]["owner_user_id"] = str(case.other.user_id)
        elif drift == "call":
            receipt["metadata"]["call_id"] = "another-call"
        elif drift == "uri":
            receipt["uri"] = "/api/agent/runs/another-run/artifacts/another-artifact"
        else:
            artifact_path(kwargs["runtime_context"]["run_id"], receipt["artifact_id"]).write_bytes(
                b'{"corrupted":true}'
            )
        return result

    monkeypatch.setattr(
        executor, "execute_employee_task_local", corrupt_receipt_after_real_publication
    )
    first, replay = case.execute(), case.execute()
    assert first["success"] is replay["success"] is False
    assert first["execution_state"] == replay["execution_state"] == "unknown"
    assert first["requires_reconciliation"] is replay["requires_reconciliation"] is True
    assert first["run_id"] == replay["run_id"] and replay["deduplicated"] is True
    assert not first.get("artifacts") and not replay.get("artifacts")
    with tenant_scope(case.owner.tenant_id):
        stored = case.repository.get(first["run_id"])
        assert stored is not None and stored.status == "blocked" and stored.artifacts == []
        assert stored.final_output["admin_employee_receipt"]["success"] is False
    assert len(case.seen) == 1


def test_late_reader_receipt_does_not_overwrite_cancelled_run(installed_reader, monkeypatch):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.artifact_files import read_verified_run_file
    from app.application.employee_runtime import executor
    from app.infrastructure.tenant_scope import tenant_scope

    case = installed_reader
    execute = executor.execute_employee_task_local
    cancelled_snapshots = []

    def cancel_after_actual_file_publication(*args, **kwargs):
        result = execute(*args, **kwargs)
        assert result["success"] is True
        run_id = kwargs["runtime_context"]["run_id"]
        [receipt] = result["artifacts"]
        assert json.loads(read_verified_run_file(run_id, receipt))["rows"] == [{"amount": "20"}]
        cancelled = AgentOrchestrator().cancel_run(run_id, requested_by=str(case.owner.user_id))
        assert cancelled is not None and cancelled.status == "cancelled"
        cancelled_snapshots.append(cancelled.to_dict())
        return result

    monkeypatch.setattr(
        executor, "execute_employee_task_local", cancel_after_actual_file_publication
    )
    first = case.execute()
    with tenant_scope(case.owner.tenant_id):
        reconciled = case.repository.get(first["run_id"]).to_dict()
    replay = case.execute()
    assert first["success"] is replay["success"] is False
    assert first["execution_state"] == replay["execution_state"] == "unknown"
    assert first["requires_reconciliation"] and replay["requires_reconciliation"]
    assert first["run_id"] == replay["run_id"] and replay["deduplicated"] is True
    with tenant_scope(case.owner.tenant_id):
        stored = case.repository.get(first["run_id"])
        previous = cancelled_snapshots[0]
        assert stored.status == previous["status"] == "cancelled"
        assert stored.to_dict() == reconciled
        assert stored.steps[0].to_dict() == previous["steps"][0]
        [late_call] = stored.tool_calls
        assert late_call.call_id == previous["tool_calls"][0]["call_id"]
        [observed_file] = late_call.output["artifacts"]
        assert json.loads(read_verified_run_file(stored.run_id, observed_file))["rows"] == [
            {"amount": "20"}
        ]
        assert (
            len([e for e in stored.events if e.event_type == "employee.receipt_after_control"]) == 1
        )
        assert stored.artifacts == [] and "admin_employee_receipt" not in stored.final_output
    assert not first.get("artifacts") and not replay.get("artifacts")
    assert len(case.seen) == len(cancelled_snapshots) == 1


@pytest.mark.parametrize("producer_drift", [False, True])
def test_default_admin_admission_binds_real_reader_artifact_to_original_call(
    installed_reader, producer_drift
):
    from app.application.admin_control.employee_run import EmployeeWork, execute_admitted_employee
    from app.application.employee_runtime.executor import execute_employee_task_local
    from app.infrastructure.tenant_scope import tenant_scope

    case = installed_reader
    work = EmployeeWork(
        "csv-full-read-employee",
        "read",
        dict(case.params),
        case.owner.user_id,
        case.owner.tenant_id,
        case.owner.session_id,
        case.owner.context["workspace_root"],
        "admin-original-reader",
        dict(case.owner.context),
    )

    def execute(admitted):
        result = execute_employee_task_local(
            admitted.employee_id,
            admitted.task,
            admitted.payload,
            user_id=admitted.user_id,
            runtime_context=admitted.runtime_context,
        )
        if producer_drift:
            admitted.runtime_context.update(call_id="rewritten-call", input_sha256="0" * 64)
            result["artifacts"][0]["metadata"].update(
                call_id="rewritten-call", params_sha256="0" * 64
            )
        return result

    with tenant_scope(case.owner.tenant_id):
        result = execute_admitted_employee(work, execute)
        stored = case.repository.get(result["run_id"])
        assert (
            stored is not None
            and stored.metadata["runtime_context"]["source"] == "admin_employee_execute"
        )
        if producer_drift:
            assert result["success"] is False and result["execution_state"] == "unknown", result
            assert stored.artifacts == [] and stored.status == "blocked"
            replay = execute_admitted_employee(work, execute)
            assert replay["run_id"] == stored.run_id and replay["deduplicated"] is True
            assert replay["success"] is False and replay["execution_state"] == "unknown"
            assert result["retryable"] is replay["retryable"] is False
        else:
            assert result["success"] is True, result
            [receipt] = result["artifacts"]
            assert receipt["metadata"]["call_id"] == stored.tool_calls[0].call_id
            assert [artifact.artifact_id for artifact in stored.artifacts] == [
                receipt["artifact_id"]
            ]
    assert len(case.seen) == 1


@pytest.mark.parametrize("scope", ["missing", "forged", "mismatch", "revoked"])
def test_mobile_backend_revalidates_session_before_execution(trusted_actor, monkeypatch, scope):
    from app.db.models.user import Session
    from app.fastapi_routes.mobile_extensions.backends import execute_employee

    actor = trusted_actor()
    context = actor.context
    if scope == "missing":
        context = {}
    elif scope == "forged":
        context = {"_actor_authorization": {"role": "admin"}}
    elif scope == "revoked":
        with actor.factory.begin() as db:
            db.delete(db.get(Session, actor.session_row_id))
    run = MagicMock(side_effect=AssertionError("must not execute"))
    monkeypatch.setattr(
        "app.application.employee_runtime.executor.execute_employee_task_local", run
    )
    result = execute_employee(
        "excel-generate-employee",
        "task",
        {},
        user_id=actor.user_id + (scope == "mismatch"),
        workspace_root=None,
        session_id="mobile",
        runtime_context=context,
    )
    assert result["error_code"] == "tool_identity_required"
    run.assert_not_called()


def test_mobile_primary_dispatch_uses_live_authority(trusted_actor, monkeypatch):
    from app.application.admin_control.duty_dispatch import platform_employee_actor
    from app.application.employee_runtime.tool_scope import host_employee_denial
    from app.db.models.user import Session
    from app.fastapi_routes.mobile_extensions.backends import execute_employee
    from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope
    from app.mod_sdk.product_plane import company_duty_session

    actor = trusted_actor(tenant_id=7, role="admin", tier="admin")
    with actor.factory.begin() as db:
        row = db.get(Session, actor.session_row_id)
        row.tenant_id, row.account_kind = 7, "admin"
        row.market_is_admin, row.market_user_id = True, 41
    binding = bind_agent_actor_scope(session_id=actor.session_id, user_id=str(actor.user_id))
    context = dict(actor.context, _actor_authorization=binding, source="mobile_app")
    monkeypatch.setenv("XCAGI_PRIMARY_ADMIN", "7:41")
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    monkeypatch.setattr("app.node_role.company_platform_host", lambda: True)
    monkeypatch.setattr("app.node_role.passive_node_enabled", lambda: False)
    employee = "employee-interview-assistant"
    queued = MagicMock(return_value={"runtime": "xiaox", "execution_state": "queued"})
    monkeypatch.setattr("app.application.agent_runtime.gateway.run_runtime_task", queued)

    def send():
        return execute_employee(
            employee, "提问", {"allow_write": True}, user_id=actor.user_id,
            session_id=None, workspace_root=None, runtime_context=context,
        )

    assert not platform_employee_actor(context)
    assert company_duty_session(employee, context)
    assert not host_employee_denial([employee], {}, context)
    assert send() == queued.return_value
    assert queued.call_args.kwargs["input_data"]["employee_call"] == {
        "employee_id": employee, "task": "提问", "input": {},
    }
    assert not company_duty_session(employee, dict(context, tenant_id="8"))
    assert not company_duty_session(employee, dict(context, mod_id="other"))
    monkeypatch.setenv("XCAGI_PRIMARY_ADMIN", "7:42")
    assert not company_duty_session(employee, context)
    assert send()["error_code"] == "employee_host_admin_required"
    queued.assert_called_once()
