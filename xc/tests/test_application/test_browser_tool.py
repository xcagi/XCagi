"""Real Agent authority/schema/artifact persistence with only Playwright mocked.

Actual Chromium behavior is covered separately by test_browser_runtime.py.
"""

from __future__ import annotations

import errno
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.application.agent_orchestrator import artifact_files
from app.application.agent_orchestrator.approval_grant import (
    consume_approval_grant,
    issue_approval_grant,
)
from app.application.agent_orchestrator.run_models import AgentRun, AgentStep, artifact_from_dict
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_background import task_execution_context
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.agent_orchestrator.tool_spec import build_tool_specs_v2, validate_tool_call
from app.application.tools import browser
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode, plan_to_dict
from app.db.models.user import User
from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope
from app.infrastructure.browser import runtime
from tests.test_application.test_authenticated_principal_propagation import (
    sessions as _sessions_fixture,
)

sessions = _sessions_fixture


def execute_params():
    return {
        "url": "https://allowed.example/form",
        "steps": [{"action": "click", "locator": {"role": "button", "name": "Submit"}}],
        "verify": [{"kind": "text", "locator": {"selector": "#receipt"}, "expected": "saved"}],
    }


@pytest.fixture
def harness(sessions, monkeypatch, tmp_path):
    with sessions() as db:
        db.get(User, 71).role = "admin"
        db.commit()
    repository = SQLAlchemyAgentRunRepository(session_factory=sessions)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository._agent_run_repository", repository
    )
    monkeypatch.setattr(artifact_files, "get_app_data_dir", lambda: str(tmp_path / "data"))
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "idempotency.sqlite"))
    monkeypatch.setenv(
        "XCAGI_BROWSER_ALLOWED_ORIGINS",
        json.dumps({"7": ["https://allowed.example"], "8": ["https://foreign.example"]}),
    )
    calls, behavior = [], {}

    async def driver(plan, **options):
        calls.append((deepcopy(plan), options))
        options["before_action"]()
        if "build" in behavior:
            return behavior["build"](plan, options)
        return {
            "success": True,
            "verified": not plan["observe"],
            "outcome": "observed" if plan["observe"] else "succeeded",
            "url": plan["url"],
            "snapshot": "untrusted page content",
            "steps": [],
            "verification": [{"kind": "text", "status": "passed"}],
            "artifacts": [],
        }

    monkeypatch.setattr(runtime, "execute_browser_plan", driver)

    def task(action="execute", *, approved=True, params=None):
        if params is None:
            params = execute_params() if action == "execute" else {"url": "https://allowed.example"}
        context = {
            "user_id": "71",
            "actor_id": "71",
            "tenant_id": "7",
            "_actor_authorization": bind_agent_actor_scope(session_id="valid", user_id="71"),
        }
        step = AgentStep("browser", "browser", action, deepcopy(params), status="waiting_user")
        plan = PlanGraph(
            "browser-plan",
            "browser task",
            nodes=[WorkflowNode(step.node_id, step.tool_id, step.action, deepcopy(step.params))],
        )
        run = AgentRun(
            "71",
            "operate the approved site",
            status="running",
            steps=[step],
            metadata={"runtime_context": deepcopy(context), "plan": plan_to_dict(plan)},
        )
        if approved:
            grant = issue_approval_grant(run, principal_id="71")
            assert grant is not None
            claims = consume_approval_grant(grant["grant"], run=run, principal_id="71")
            run.metadata["approval_receipt"] = {
                "grant_id": claims["jti"],
                "step_id": step.step_id,
                "tool_id": "browser",
                "action": action,
                "approved_by": "71",
                "params_sha256": claims["params_sha256"],
            }
        step.status = "running"
        repository.save(run)
        context.update(run_id=run.run_id, step_id=step.step_id, **task_execution_context(run, step))
        return run, step, context

    def upload(*, owner="71", tenant="7", content=b"owned evidence"):
        source = AgentRun(
            owner,
            "source artifact",
            status="completed",
            metadata={"runtime_context": {"user_id": owner, "tenant_id": tenant}},
        )
        artifact = artifact_files.store_run_file(
            source.run_id, content, name="evidence.txt", owner_user_id=int(owner), tenant_id=tenant
        )
        source.artifacts = [artifact_from_dict(artifact)]
        repository.save(source)
        return {"run_id": source.run_id, "artifact_id": artifact["artifact_id"]}

    return SimpleNamespace(
        task=task, upload=upload, repository=repository, calls=calls, behavior=behavior
    )


def test_registered_executor_persists_bound_screenshot_download_and_receipt(harness):
    def build(plan, options):
        folder = options["artifact_dir"]
        png = folder / "screenshot.png"
        Image.new("RGB", (2, 2), "black").save(png)
        download = folder / "download.txt"
        download.write_bytes(b"approved receipt")
        return {
            "success": True,
            "verified": True,
            "outcome": "succeeded",
            "snapshot": "untrusted content omitted from durable receipt",
            "verification": [{"kind": "text", "status": "passed"}],
            "artifacts": [
                {
                    "path": str(path),
                    "name": path.name,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "size": path.stat().st_size,
                }
                for path in (png, download)
            ],
        }

    harness.behavior["build"] = build
    params = {**execute_params(), "screenshot": True}
    run, step, context = harness.task(params=params)
    spec = build_tool_specs_v2()[("browser", "execute")]
    assert spec.risk == "high" and not spec.idempotent and not spec.read_only
    assert validate_tool_call("browser", "execute", params).ok
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is True and result["verified"] is True, result
    assert result["run_id"] == run.run_id and result["untrusted_page_content"] is True
    plan, options = harness.calls[0]
    assert plan["screenshot"] is True and plan["observe"] is False
    assert options["allowed_origins"] == frozenset({"https://allowed.example"})
    assert not options["artifact_dir"].exists()
    artifacts = {item["name"]: item for item in result["artifacts"]}
    assert set(artifacts) == {"screenshot.png", "download.txt", "browser-receipt.json"}
    for item in artifacts.values():
        content = artifact_files.read_verified_run_file(run.run_id, item)
        assert item["metadata"]["sha256"] == hashlib.sha256(content).hexdigest()
        assert item["metadata"]["owner_user_id"] == "71" and item["metadata"]["tenant_id"] == "7"
    receipt = json.loads(
        artifact_files.read_verified_run_file(run.run_id, artifacts["browser-receipt.json"])
    )
    assert receipt["run_id"] == run.run_id and receipt["verified"] is True
    assert "snapshot" not in receipt and len(receipt["artifacts"]) == 2


def test_observe_uses_authenticated_tenant_policy_without_write_approval(harness):
    run, step, context = harness.task("observe", approved=False)
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is True and result["verified"] is False, result
    assert result["run_id"] == run.run_id and result["untrusted_page_content"] is True
    assert harness.calls[0][1]["allowed_origins"] == frozenset({"https://allowed.example"})


@pytest.mark.parametrize("failure", ["zip", "bin", "storage"])
def test_undelivered_download_keeps_downloadable_receipt_and_blocks_reexecution(
    harness, monkeypatch, failure
):
    from zipfile import ZipFile

    from app.application.agent_orchestrator.artifact_attachment import ArtifactAttachmentMixin
    from app.application.agent_orchestrator.tool_executor import execute_with_tool_deadline
    from app.fastapi_routes.domains.agent.artifact_routes import download_agent_artifact
    from app.infrastructure.auth.agent_principal import require_agent_principal
    from tests.test_application.test_authenticated_principal_propagation import request

    name = "download." + ("txt" if failure == "storage" else failure)
    original_store = artifact_files.store_run_file
    stored_names = []
    observed = {}

    def store(run_id, content, **kwargs):
        stored_names.append(kwargs["name"])
        if failure == "storage" and kwargs["name"] == name:
            raise OSError("synthetic private storage detail")
        return original_store(run_id, content, **kwargs)

    monkeypatch.setattr(artifact_files, "store_run_file", store)

    def build(plan, options):
        folder = options["artifact_dir"]
        download = folder / name
        if failure == "zip":
            with ZipFile(download, "w") as archive:
                archive.writestr("receipt.txt", "approved receipt")
        else:
            download.write_bytes(b"approved receipt")
        png = folder / "screenshot.png"
        Image.new("RGB", (2, 2), "black").save(png)
        observed.update(
            success=True,
            verified=True,
            outcome="succeeded",
            steps=[
                {"index": i, "action": step["action"], "status": "completed"}
                for i, step in enumerate(plan["steps"])
            ],
            verification=[{"kind": "text", "status": "passed"}],
            snapshot="untrusted content excluded from durable receipt",
            artifacts=[
                {
                    "path": str(path),
                    "name": path.name,
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "size": path.stat().st_size,
                }
                for path in (download, png)
            ],
        )
        return deepcopy(observed)

    harness.behavior["build"] = build
    params = {**execute_params(), "screenshot": True}
    params["steps"].append({"action": "download", "locator": {"role": "link", "name": "Export"}})
    run, step, context = harness.task(params=params)
    executor = AgentToolExecutor()
    # Exercise the public synchronous deadline branch with the real authority,
    # ledger and artifact store; spawned Chromium has its own required CI contract.
    monkeypatch.setattr(executor, "execute_with_deadline", None)
    monkeypatch.delenv("XCAGI_AGENT_TOOL_HARD_TIMEOUT_REQUIRED", raising=False)
    result = execute_with_tool_deadline(executor, step, runtime_context=context, timeout_seconds=30)
    assert result["success"] is False and result["outcome"] == "unknown", result
    assert result["error_code"] == "browser_artifact_persistence_failed"
    assert result["execution_outcome"] == "succeeded" and result["verified"] is True
    assert result["delivery_status"] == "incomplete"
    assert result["retryable"] is False and result["reconciliation_required"] is True
    assert (
        result["steps"] == observed["steps"] and result["verification"] == observed["verification"]
    )
    unsaved = result["unsaved_artifacts"]
    assert unsaved == [
        {
            "name": name,
            "status": "not_saved",
            "error_code": "browser_artifact_storage_failed"
            if failure == "storage"
            else "browser_artifact_format_unsupported",
            "sha256": observed["artifacts"][0]["sha256"],
            "size_bytes": observed["artifacts"][0]["size"],
        }
    ]
    if failure != "storage":
        assert name not in stored_names  # Shared format policy rejects before storage.
    assert not harness.calls[0][1]["artifact_dir"].exists()
    assert str(harness.calls[0][1]["artifact_dir"]) not in json.dumps(result)
    assert "synthetic private storage detail" not in json.dumps(result)

    # Use the same attachment hook as StepExecution, then the authenticated route.
    step.output = result
    ArtifactAttachmentMixin()._attach_artifacts_from_payload(
        run, result, source="browser.execute", extra_metadata={"step_id": step.step_id}
    )
    harness.repository.save(run)
    saved_run = harness.repository.get(run.run_id)
    artifacts = {item.name: item for item in saved_run.artifacts}
    assert set(artifacts) == {"screenshot.png", "browser-receipt.json"}
    receipt = artifacts["browser-receipt.json"]
    response = download_agent_artifact(
        run.run_id, receipt.artifact_id, require_agent_principal(request("valid"), x_user_id=None)
    )
    assert response.status_code == 200
    document = json.loads(response.body)
    assert document["success"] is False and document["execution_outcome"] == "succeeded"
    assert document["verified"] is True and document["verification"] == observed["verification"]
    assert document["steps"] == observed["steps"] and document["unsaved_artifacts"] == unsaved
    assert "snapshot" not in document and "path" not in json.dumps(document)
    assert [item["name"] for item in document["artifacts"]] == ["screenshot.png"]
    assert receipt.metadata["sha256"] == hashlib.sha256(response.body).hexdigest()
    assert receipt.metadata["owner_user_id"] == "71" and receipt.metadata["tenant_id"] == "7"
    denied = download_agent_artifact(
        run.run_id, receipt.artifact_id, require_agent_principal(request("other"), x_user_id=None)
    )
    assert denied.status_code == 403
    replay = execute_with_tool_deadline(executor, step, runtime_context=context, timeout_seconds=30)
    assert replay["success"] is False and replay["retryable"] is False
    assert replay["execution_outcome"] == "succeeded" and replay["artifacts"] == result["artifacts"]
    assert len(harness.calls) == 1


def test_receipt_storage_failure_preserves_actual_execution_and_never_repeats(harness, monkeypatch):
    def store(*args, **kwargs):
        raise OSError("synthetic private storage detail")

    monkeypatch.setattr(artifact_files, "store_run_file", store)
    _, step, context = harness.task()
    executor = AgentToolExecutor()
    result = executor.execute(step, runtime_context=context)
    assert (
        result["success"] is False and result["error_code"] == "browser_receipt_persistence_failed"
    )
    assert result["execution_outcome"] == "succeeded" and result["verified"] is True
    assert result["verification"] == [{"kind": "text", "status": "passed"}]
    assert result["artifacts"] == [] and result["delivery_status"] == "incomplete"
    assert result["retryable"] is False and result["reconciliation_required"] is True
    assert "synthetic private storage detail" not in json.dumps(result)
    replay = executor.execute(step, runtime_context=context)
    assert replay["success"] is False and replay["execution_outcome"] == "succeeded"
    assert len(harness.calls) == 1


@pytest.mark.parametrize("proof", ["missing", "wrong-action", "wrong-digest", "unconsumed"])
def test_effects_require_exact_consumed_approval_before_runtime(harness, sessions, proof):
    from app.db.models.agent_approval import AgentApprovalConsumption

    run, step, context = harness.task(approved=proof != "missing")
    if proof == "wrong-action":
        run.metadata["approval_receipt"]["action"] = "observe"
    elif proof == "wrong-digest":
        run.metadata["approval_receipt"]["params_sha256"] = "different-params"
    elif proof == "unconsumed":
        with sessions() as db:
            db.delete(
                db.get(AgentApprovalConsumption, run.metadata["approval_receipt"]["grant_id"])
            )
            db.commit()
    harness.repository.save(run)
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is False and not harness.calls


def test_registered_dispatch_cannot_skip_the_executor_authority_scope(harness):
    from app.application.facades.tools_facade import execute_registered_workflow_tool

    _, step, context = harness.task()
    result = execute_registered_workflow_tool(
        "browser", "execute", {**step.params, "_runtime_context": context}
    )
    assert result["success"] is False and result["execution_status"] == "not_started"
    assert not harness.calls


@pytest.mark.parametrize(
    "extra",
    [
        {"allowed_origins": ["https://evil.example"]},
        {"executable_path": "/tmp/browser"},
        {"tenant_id": "8"},
    ],
)
def test_model_parameters_cannot_override_tenant_or_browser_operator_policy(harness, extra):
    _, step, context = harness.task(params={**execute_params(), **extra})
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is False and not harness.calls


def test_missing_tenant_origin_policy_prevents_runtime(harness, monkeypatch):
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", '{"8":["https://allowed.example"]}')
    _, step, context = harness.task()
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is False and not harness.calls


@pytest.mark.parametrize(
    "source",
    [
        "owned",
        "foreign-user",
        "foreign-tenant",
        "corrupt",
        "oversize",
        "missing-file",
        "missing-directory",
        "stat-eio",
        "read-eio",
    ],
)
def test_upload_resolves_only_verified_owned_artifacts(harness, monkeypatch, source):
    reference = harness.upload(
        owner="81" if source == "foreign-user" else "71",
        tenant="8" if source == "foreign-tenant" else "7",
    )
    if source == "corrupt":
        artifact_files.artifact_path(reference["run_id"], reference["artifact_id"]).write_bytes(
            b"tampered"
        )
    path = artifact_files.artifact_path(reference["run_id"], reference["artifact_id"])
    if source == "oversize":
        monkeypatch.setattr(browser, "MAX_ARTIFACT_BYTES", 4)
    if source == "missing-file":
        path.unlink()
    if source == "missing-directory":
        path.unlink()
        path.parent.rmdir()
    if source == "stat-eio":
        original_stat = Path.stat

        def fail_stat(self, *args, **kwargs):
            if self == path:
                raise OSError(errno.EIO, "injected stat I/O failure")
            return original_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", fail_stat)
    if source == "read-eio":
        original_read = artifact_files.read_verified_run_file

        def fail_read(run_id, artifact):
            if run_id == reference["run_id"] and artifact["artifact_id"] == reference["artifact_id"]:
                raise OSError(errno.EIO, "injected read I/O failure")
            return original_read(run_id, artifact)

        monkeypatch.setattr(artifact_files, "read_verified_run_file", fail_read)
    params = execute_params()
    params["steps"] = [{"action": "upload", "locator": {"label": "Evidence"}, "files": [reference]}]
    _, step, context = harness.task(params=params)
    result = AgentToolExecutor().execute(step, runtime_context=context)
    if source == "owned":
        assert result["success"] is True, result
        assert harness.calls[0][0]["steps"][0]["files"] == [
            {"name": "evidence.txt", "mime_type": "text/plain", "buffer": b"owned evidence"}
        ]
    else:
        assert result["success"] is False and not harness.calls
    if source in {"missing-file", "missing-directory", "stat-eio", "read-eio"}:
        assert result["error_code"] == "browser_upload_artifact_unavailable"
        assert result["execution_status"] == "not_started"
        assert result["retryable"] is False


def test_file_chooser_io_failure_after_start_remains_an_unknown_execution(
    harness, monkeypatch
):
    reference = harness.upload()
    params = execute_params()
    params["steps"] = [
        {
            "action": "upload",
            "locator": {"label": "Evidence"},
            "chooser_origin": "https://allowed.example",
            "files": [reference],
        }
    ]
    _, step, context = harness.task(params=params)

    def fail_read(run_id, artifact):
        raise OSError(errno.EIO, "injected read I/O after browser start")

    def fail_at_click(plan, options):
        monkeypatch.setattr(artifact_files, "read_verified_run_file", fail_read)
        options["recheck_upload"](0)

    harness.behavior["build"] = fail_at_click
    result = AgentToolExecutor().execute(step, runtime_context=context)

    assert result["success"] is False
    assert result.get("execution_status") != "not_started"
    assert result["retryable"] is False
    assert result["reconciliation_required"] is True
    assert len(harness.calls) == 1


@pytest.mark.parametrize("change", ["corrupt", "tenant", "origin"])
def test_file_chooser_rechecks_artifact_and_destination_before_delivery(
    harness, monkeypatch, change
):
    reference = harness.upload()
    params = execute_params()
    params["steps"] = [
        {
            "action": "upload",
            "locator": {"label": "Evidence"},
            "chooser_origin": "https://allowed.example",
            "files": [reference],
        }
    ]
    _, step, context = harness.task(params=params)

    def change_at_click(plan, options):
        if change == "corrupt":
            artifact_files.artifact_path(reference["run_id"], reference["artifact_id"]).write_bytes(
                b"changed"
            )
        elif change == "tenant":
            run = harness.repository.get(reference["run_id"])
            run.metadata["runtime_context"]["tenant_id"] = "8"
            harness.repository.save(run)
        else:
            monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", "{}")
        options["recheck_upload"](0)
        raise AssertionError("changed upload authorization was accepted")

    harness.behavior["build"] = change_at_click
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is False
    assert len(harness.calls) == 1


@pytest.mark.parametrize(
    "damage", ["escape", "symlink", "digest", "oversize", "size", "missing_size"]
)
def test_invalid_runtime_artifacts_block_success_and_are_not_replayed(
    harness, monkeypatch, tmp_path, damage
):
    def build(plan, options):
        path = options["artifact_dir"] / "download.txt"
        if damage in {"escape", "symlink"}:
            outside = tmp_path / "outside.txt"
            outside.write_bytes(b"outside artifact")
            if damage == "symlink":
                path.symlink_to(outside)
            else:
                path = outside
        else:
            path.write_bytes(b"receipt")
        return {
            "success": True,
            "verified": True,
            "artifacts": [
                {
                    "path": str(path),
                    "name": "download.txt",
                    "sha256": "wrong"
                    if damage == "digest"
                    else hashlib.sha256(path.read_bytes()).hexdigest(),
                    **(
                        {}
                        if damage == "missing_size"
                        else {"size": path.stat().st_size + (1 if damage == "size" else 0)}
                    ),
                }
            ],
        }

    harness.behavior["build"] = build
    if damage == "oversize":
        monkeypatch.setattr(browser, "MAX_ARTIFACT_BYTES", 4)
    run, step, context = harness.task()
    executor = AgentToolExecutor()
    result = executor.execute(step, runtime_context=context)
    assert result["success"] is False and result["outcome"] == "unknown", result
    assert result["retryable"] is False and result["reconciliation_required"] is True
    assert result["unsaved_artifacts"][0]["error_code"] == "browser_artifact_invalid"
    assert result["verified"] is True and "sha256" not in result["unsaved_artifacts"][0]
    assert [item["name"] for item in result["artifacts"]] == ["browser-receipt.json"]
    receipt = json.loads(artifact_files.read_verified_run_file(run.run_id, result["artifacts"][0]))
    assert receipt["unsaved_artifacts"] == result["unsaved_artifacts"]
    repeated = executor.execute(step, runtime_context=context)
    assert repeated["success"] is False and len(harness.calls) == 1


def test_action_callback_rechecks_cancelled_run_before_next_effect(harness):
    run, step, context = harness.task()

    def build(plan, options):
        run.status = "cancelled"
        harness.repository.save(run)
        options["before_action"]()
        pytest.fail("cancelled browser task reached a subsequent effect")

    harness.behavior["build"] = build
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] is False and result["outcome"] == "unknown", result
    assert result["retryable"] is False


def test_observation_query_uses_original_authority_and_schema(harness):
    from pydantic import ValidationError

    from app.domain.browser_contract import parse_browser_plan

    params = {"url": "https://allowed.example", "query": "order-42"}
    assert validate_tool_call("browser", "observe", params).ok
    for query in ("x" * 257, "x " * 17, 42):
        with pytest.raises(ValidationError):
            parse_browser_plan("observe", {**params, "query": query})
    with pytest.raises(ValidationError):
        parse_browser_plan("execute", {**execute_params(), "query": "order-42"})
    run, step, context = harness.task("observe", approved=False, params=params)
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert result["success"] and not result["verified"] and result["run_id"] == run.run_id
    assert harness.calls[0][0]["query"] == "order-42"
    assert harness.calls[0][1]["allowed_origins"] == frozenset({"https://allowed.example"})


def test_single_download_contract_rejects_multi_file_intent_before_dispatch(harness):
    from app.domain.browser_contract import parse_browser_plan

    params = execute_params()
    download = {"action": "download", "locator": {"role": "button", "name": "Export"}}
    params["steps"] = [download]
    assert validate_tool_call("browser", "execute", params).ok
    download["expected_downloads"] = 1
    assert validate_tool_call("browser", "execute", params).ok
    assert parse_browser_plan("execute", params).steps[0].expected_downloads == 1
    for value in (True, "1", None, 0, 2):
        download["expected_downloads"] = value
        rejected = validate_tool_call("browser", "execute", params)
        assert not rejected.ok
        with pytest.raises(ValueError):
            parse_browser_plan("execute", params)
    assert "多附件导出未执行" in rejected.message
    assert (
        browser.execute_browser("execute", params, {})["error_code"]
        == "browser_multi_download_unsupported"
    )
    run, step, context = harness.task(params=params)
    result = AgentToolExecutor().execute(step, runtime_context=context)
    assert not result["success"] and not harness.calls


def test_saved_download_readback_error_is_not_a_successful_delivery(harness, tmp_path, monkeypatch):
    run, _, _ = harness.task()
    data = b"test-owned export"
    source = tmp_path / "download-report.txt"
    source.write_bytes(data)
    result = {
        "success": True,
        "verified": True,
        "outcome": "succeeded",
        "steps": [{"index": 0, "action": "download", "status": "completed"}],
        "artifacts": [
            {
                "path": str(source),
                "name": source.name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "download": {"tab": "main", "step_index": 0, "display_name": "report.txt"},
            }
        ],
    }
    monkeypatch.setattr(
        artifact_files, "read_verified_run_file", lambda *_: b"different stored bytes"
    )
    browser._persist_artifacts(
        result, tmp_path, run.run_id, 71, "7", {}, expected_download_steps={0: "main"}
    )
    assert not result["success"] and not result["retryable"]
    assert result["delivery_status"] == "incomplete" and result["reconciliation_required"]
    assert not result.get("downloads")
    assert result["unsaved_artifacts"][0]["download"]["display_name"] == "report.txt"
    assert [item["name"] for item in result["artifacts"]] == ["browser-receipt.json"]


@pytest.mark.parametrize(
    "case,events,success",
    [
        ("missing", [], False),
        ("partial", [(0, "main")], False),
        ("duplicate", [(0, "main"), (0, "main")], False),
        ("partial_duplicate", [(0, "main"), (0, "main"), (1, "main")], False),
        ("unbound", [(1, None)], False),
        ("unapproved_step", [(1, "main")], False),
        ("wrong_tab", [(0, "other")], False),
        ("prefilled", [], False),
        ("single", [(0, "main")], True),
        ("two_steps", [(0, "main"), (1, "main")], True),
    ],
)
def test_approved_download_steps_require_verified_delivery(harness, case, events, success):
    params = execute_params()
    params["steps"] = [
        {"action": "download", "locator": {"role": "button", "name": "Export"}}
    ]
    if case in {"partial", "partial_duplicate", "two_steps"}:
        params["steps"].append(deepcopy(params["steps"][0]))

    def build(plan, options):
        steps = [
            {"index": i, "action": step["action"], "status": "completed"}
            for i, step in enumerate(plan["steps"])
        ]
        artifacts = []
        if case in {"unapproved_step", "unbound"}:
            steps.append({"index": 1, "action": "download", "status": "completed"})
        if case == "unbound":
            steps[1]["tab"] = None
        if case == "wrong_tab":
            steps[0]["tab"] = "other"
        for i, (index, tab) in enumerate(events):
            path = options["artifact_dir"] / f"download-{i}.txt"
            content = b"same approved report"
            path.write_bytes(content)
            artifacts.append(
                {
                    "path": str(path),
                    "name": path.name,
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "download": {"step_index": index, "tab": tab, "display_name": "report.txt"},
                }
            )
        result = {
            "success": True,
            "verified": True,
            "outcome": "succeeded",
            "steps": steps,
            "artifacts": artifacts,
        }
        if case == "prefilled":
            result["downloads"] = [{"step_index": 0, "tab": "main", "artifact_id": "unverified"}]
        return result

    harness.behavior["build"] = build
    run, step, context = harness.task(params=params)
    executor = AgentToolExecutor()
    result = executor.execute(step, runtime_context=context)
    assert result["success"] is success, result
    receipt = next(item for item in result["artifacts"] if item["name"] == "browser-receipt.json")
    saved = json.loads(artifact_files.read_verified_run_file(run.run_id, receipt))
    assert saved["success"] is success
    assert saved.get("downloads", []) == result.get("downloads", [])
    if success:
        assert len(result["downloads"]) == len(events)
        # Identical content is stored once while distinct approved steps retain their receipts.
        assert len({item["artifact_id"] for item in result["downloads"]}) == 1
    else:
        assert result["delivery_status"] == "incomplete"
        assert result["execution_outcome"] == "succeeded"
        assert not result["retryable"] and result["reconciliation_required"]
        assert result["verified"] is True
        if case in {"prefilled", "unapproved_step", "unbound", "wrong_tab", "missing", "duplicate"}:
            assert not result.get("downloads")
            assert [item["name"] for item in result["artifacts"]] == ["browser-receipt.json"]
        if case == "partial_duplicate":
            assert [(item["step_index"], item["tab"]) for item in result["downloads"]] == [
                (1, "main")
            ]
            assert [item["name"] for item in result["artifacts"]] == [
                "download-2.txt", "browser-receipt.json"
            ]

        repeated = executor.execute(step, runtime_context=context)
        assert not repeated["success"] and len(harness.calls) == 1
