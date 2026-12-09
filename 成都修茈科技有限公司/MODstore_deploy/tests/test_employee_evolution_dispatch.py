from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modstore_server import employee_autonomy_service, models
from modstore_server.admin_employee_autonomy_api import router
from modstore_server.api.deps import get_current_user, require_admin
from modstore_server.duty_workforce_contracts import load_reviewed_duty_manifest
from modstore_server.employee_evolution_dispatch import (
    CuratorCandidateDenied,
    _candidate_archive,
    curator_dispatch_target,
    execute_approved_evolution,
)
from modstore_server.employee_runtime import parse_employee_config_v2
from modstore_server.integrations.repository_packages import load_repository_module
from modstore_server.models import (
    CatalogItem,
    EmployeeEvolutionRecord,
    EmployeeExecutionMetric,
    EmployeeSuggestion,
    User,
    get_session_factory,
    init_db,
)


def test_candidate_rejects_changes_to_structured_prompt_prefix(tmp_path):
    manifest = load_reviewed_duty_manifest("doc-knowledge-curator")
    manifest["employee_config_v2"]["cognition"]["agent"]["role"] = {"name": "知识策展员"}
    before = parse_employee_config_v2(manifest)["cognition"]["agent"]["system_prompt"].strip()
    source = tmp_path / "employee.xcemp"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("doc-knowledge-curator/manifest.json", json.dumps(manifest))
    record = EmployeeEvolutionRecord(
        employee_id="doc-knowledge-curator", prompt_before=before, prompt_after="不同的角色约束"
    )
    with pytest.raises(CuratorCandidateDenied, match="employee_pack_structured_prompt_changed"):
        _candidate_archive(source, hashlib.sha256(source.read_bytes()).hexdigest(), record)


def _evolution_case(tmp_path, monkeypatch, structured=False, legacy=False):
    repo = Path(__file__).resolve().parents[3]
    catalog = tmp_path / "catalog"
    runtime = tmp_path / "runtime"
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(repo))
    monkeypatch.setenv("MODSTORE_DB_PATH", str(tmp_path / "curator.db"))
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(catalog))
    monkeypatch.setenv("MODSTORE_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("RETORT_ARTIFACT_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    events = []
    reports = []
    monkeypatch.setattr(
        employee_autonomy_service, "_publish_event", lambda *args, **kwargs: events.append(args[0])
    )
    monkeypatch.setattr(
        "modstore_server.employee_collab_reporter.report_suggestion_dispatched",
        lambda **kwargs: reports.append(kwargs["suggestion_id"]),
    )

    def forbidden_execution(*args, **kwargs):
        pytest.fail("the standalone store cannot execute a formal management employee")

    monkeypatch.setattr(
        "modstore_server.employee_executor._action_direct_python", forbidden_execution
    )
    monkeypatch.setattr(
        "modstore_server.employee_executor.execute_employee_task", forbidden_execution
    )
    # A previous test may have injected a compatibility engine; own this case's ledger.
    models._engine = None
    models._SessionFactory = None
    init_db()
    assert get_session_factory().kw["bind"].url.database == str(tmp_path / "curator.db")
    employee_id = "doc-knowledge-curator"
    manifest = load_reviewed_duty_manifest(employee_id)
    agent = manifest["employee_config_v2"]["cognition"]["agent"]
    if structured == "legacy":
        cognition = manifest["employee_config_v2"]["cognition"]
        cognition["system_prompt"] = agent["system_prompt"]
        del cognition["agent"]
    elif structured:
        agent["role"] = {"name": "知识策展员"}
        agent["behavior_rules"] = ["核对来源"]
        agent["few_shot_examples"] = [{"input": "问题", "output": "引用"}]
    before = parse_employee_config_v2(manifest)["cognition"]["agent"]["system_prompt"].strip()
    after = before + "\n核对知识条目的引用出处。"
    artifact = catalog / "files" / "existing.xcemp"
    artifact.parent.mkdir(parents=True)
    with zipfile.ZipFile(artifact, "w") as source:
        source.writestr(f"{employee_id}/manifest.json", json.dumps(manifest))
        source.writestr(f"{employee_id}/backend/employees/worker.py", b"# retained runtime")
        source.writestr("META-INF/signature.json", b"signature for the original manifest")
    original = artifact.read_bytes()
    target = curator_dispatch_target()
    with get_session_factory()() as db:
        admin = User(username="evolution-admin", password_hash="test", is_admin=True)
        suggestion = EmployeeSuggestion(
            source_employee_id="evolution-engine",
            target_employee_ids_json=json.dumps(
                ["employee-pack-curator"] if legacy else [target["employee_id"]]
            ),
            kind="employee_evolution",
            payload_json=json.dumps(
                {
                    "employee_id": employee_id,
                    "prompt_before": before,
                    "prompt_after": after,
                    **({} if legacy else {"management_skill_id": target["management_skill_id"]}),
                }
            ),
            risk_level="medium",
        )
        db.add_all(
            [
                admin,
                suggestion,
                CatalogItem(
                    pkg_id=employee_id,
                    version=manifest["version"],
                    name=manifest["name"],
                    artifact="employee_pack",
                    stored_filename=artifact.name,
                    sha256=hashlib.sha256(original).hexdigest(),
                    is_public=True,
                ),
            ]
        )
        db.flush()
        suggestion_id, admin_id = suggestion.id, admin.id
        record = EmployeeEvolutionRecord(
            employee_id=employee_id,
            created_suggestion_id=suggestion_id,
            prompt_before=before,
            prompt_after=after,
        )
        db.add(record)
        db.flush()
        record_id = record.id
        db.commit()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_admin] = lambda: User(id=admin_id, is_admin=True)
    return SimpleNamespace(
        app=app,
        suggestion_id=suggestion_id,
        record_id=record_id,
        admin_id=admin_id,
        employee_id=employee_id,
        before=before,
        after=after,
        agent=agent,
        artifact=artifact,
        original=original,
        runtime=runtime,
        events=events,
        reports=reports,
        route=f"/api/admin/employee-autonomy/suggestions/{suggestion_id}",
    )


@pytest.mark.parametrize("legacy_state", [None, "pending", "dispatched"])
@pytest.mark.parametrize("structured", [False, True, "legacy"])
def test_operator_approval_retains_original_candidate_for_management_handoff(
    tmp_path, monkeypatch, legacy_state, structured
):
    state = _evolution_case(tmp_path, monkeypatch, structured, legacy=legacy_state is not None)
    suggestion_id, admin_id = state.suggestion_id, state.admin_id
    employee_id, after, agent = state.employee_id, state.after, state.agent
    artifact, original, runtime = state.artifact, state.original, state.runtime
    assert employee_autonomy_service.dispatch_suggestion(
        suggestion_id, force_approve_if_needed=True
    ) == {
        "ok": False,
        "error": "curator_approval_required",
    }
    if legacy_state == "dispatched":
        with get_session_factory()() as db:
            row = db.get(EmployeeSuggestion, suggestion_id)
            row.approved_by_user_id = admin_id
            row.approved_at = datetime.now(UTC)
            row.status = "dispatched"
            row.created_task_ids_json = '["employee-pack-curator"]'
            db.commit()
        dispatched = employee_autonomy_service.dispatch_pending_suggestions()
        assert dispatched["pending_count"] == 1 and dispatched["ok_count"] == 0
        assert dispatched["errors"] == []
        assert employee_autonomy_service.dispatch_pending_suggestions()["processed"] == 0
    with TestClient(state.app) as client:
        route = f"/api/admin/employee-autonomy/suggestions/{suggestion_id}/approve"
        if legacy_state != "dispatched":
            assert client.get(state.route + "/handoff").status_code == 409
        response = client.post(route, json={"dispatch_now": True})
        assert response.status_code == 202, response.json()
        receipt = response.json()
        assert receipt["ok"] is False and receipt["status"] == "awaiting_host"
        assert client.post(route, json={"dispatch_now": True}).json() == receipt
        read_approved = client.post(route, json={"dispatch_now": False})
        assert read_approved.status_code == 202 and read_approved.json() == receipt
        assert client.get(state.route + "/handoff").json() == receipt
        batch = client.post(
            "/api/admin/employee-autonomy/suggestions/batch-review",
            json={"ids": [suggestion_id], "action": "approve", "dispatch_now": True},
        ).json()
        assert batch["success"] == 0 and batch["pending_count"] == 1 and batch["failed"] == 0
        assert batch["handoffs"] == [receipt]
        without_dispatch = client.post(
            "/api/admin/employee-autonomy/suggestions/batch-review",
            json={"ids": [suggestion_id], "action": "approve", "dispatch_now": False},
        ).json()
        assert without_dispatch["success"] == 0 and without_dispatch["handoffs"] == [receipt]

    assert employee_autonomy_service.dispatch_pending_suggestions()["processed"] == 0
    assert receipt["signature_status"] == "awaiting_release_signature"
    assert receipt["employee_id"] == "employee-interview-assistant"
    assert receipt["management_skill_id"] == "employee-pack-curator"
    assert state.events.count("employee.suggestion.dispatched") == 0 and state.reports == []
    assert artifact.read_bytes() == original
    private = load_repository_module("retort_engine.secure_artifacts")
    evidence = private.read_private_json(runtime / receipt["artifact_ref"], allow_legacy=False)
    candidate = base64.b64decode(evidence["files"]["candidate.xcemp"])
    assert hashlib.sha256(candidate).hexdigest() == receipt["candidate_sha256"]
    with zipfile.ZipFile(io.BytesIO(candidate)) as staged:
        actual_manifest = json.loads(staged.read(f"{employee_id}/manifest.json"))
        assert (
            parse_employee_config_v2(actual_manifest)["cognition"]["agent"]["system_prompt"]
            == after
        )
        if structured is True:
            assert (
                actual_manifest["employee_config_v2"]["cognition"]["agent"]["role"] == agent["role"]
            )
        assert staged.read(f"{employee_id}/backend/employees/worker.py") == b"# retained runtime"
        assert "META-INF/signature.json" not in staged.namelist()
    saved = json.loads(base64.b64decode(evidence["files"]["receipt.json"]))
    assert saved["handoff"] == receipt and "audit" not in saved
    assert saved["source_pack"]["sha256"] == hashlib.sha256(original).hexdigest()
    fields = receipt["host_task_fields"]
    assert fields["task_id"] == receipt["task_id"]
    assert fields["params"]["employee_id"] == receipt["employee_id"]
    assert fields["params"]["input"]["manifest"] == actual_manifest
    assert fields["params"]["input"]["management_skill_id"] == receipt["management_skill_id"]
    assert fields["params"]["input"]["management_source_ref"] == receipt["source_record"]
    assert fields["runtime_context"] == {"source": "admin_employee_workspace"}
    assert "_actor_authorization" not in json.dumps(fields)
    assert "_trusted_duty_contract_execution" not in json.dumps(fields)
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, suggestion_id)
        assert row.status == "awaiting_host" and row.approved_by_user_id == admin_id
        assert receipt["source_record"]["approved_at"] == row.approved_at.isoformat()
        assert receipt["source_record"]["evolution_record_id"] == state.record_id
        assert receipt["source_record"]["original_dispatch_refs"] == json.loads(
            row.created_task_ids_json
        )
        assert db.query(EmployeeExecutionMetric).count() == 0
        second_admin = User(username="other-admin", password_hash="test", is_admin=True)
        db.add(second_admin)
        db.flush()
        second_id = second_admin.id
        db.commit()
    retained = (runtime / receipt["artifact_ref"]).read_bytes()
    assert (
        employee_autonomy_service.approve_suggestion(suggestion_id, approved_by_user_id=second_id)
        == receipt
    )
    assert (runtime / receipt["artifact_ref"]).read_bytes() == retained
    (runtime / receipt["artifact_ref"]).unlink()
    assert employee_autonomy_service.approve_suggestion(
        suggestion_id, approved_by_user_id=admin_id
    ) == {"ok": False, "error": "curator_handoff_unverified"}
    assert not (runtime / receipt["artifact_ref"]).exists()
    with get_session_factory()() as db:
        assert db.get(EmployeeSuggestion, suggestion_id).status == "awaiting_host"
        assert db.query(EmployeeExecutionMetric).count() == 0


@pytest.mark.parametrize(
    "mutation", ["source_bytes", "source_record", "wrong_target", "wrong_skill", "revoked"]
)
def test_handoff_rejects_changed_source_or_authority(tmp_path, monkeypatch, mutation):
    state = _evolution_case(tmp_path, monkeypatch)
    employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id, dispatch_now=False
    )
    if mutation == "source_bytes":
        state.artifact.write_bytes(state.original + b"changed")
    else:
        with get_session_factory()() as db:
            suggestion = db.get(EmployeeSuggestion, state.suggestion_id)
            if mutation == "source_record":
                db.get(EmployeeEvolutionRecord, state.record_id).prompt_after = "unapproved change"
            elif mutation == "wrong_target":
                suggestion.target_employee_ids_json = '["site-content-editor"]'
            elif mutation == "wrong_skill":
                payload = json.loads(suggestion.payload_json)
                payload["management_skill_id"] = "seo-sitemap-curator"
                suggestion.payload_json = json.dumps(payload)
            else:
                db.get(User, state.admin_id).is_admin = False
            db.commit()
    denied = execute_approved_evolution(state.suggestion_id)
    assert denied["ok"] is False and "host_task_fields" not in denied
    assert denied["error"] == {
        "source_bytes": "installed_pack_archive_unavailable",
        "source_record": "evolution_record_mismatch",
    }.get(mutation, "curator_approval_required")
    assert not list(state.runtime.rglob("*.json"))
    with get_session_factory()() as db:
        assert db.query(EmployeeExecutionMetric).count() == 0
        assert db.get(EmployeeSuggestion, state.suggestion_id).status == "approved"


@pytest.mark.parametrize(
    "mutation", ["receipt", "candidate", "approval", "missing_approver", "missing_time", "revoked"]
)
def test_pending_readback_rejects_changed_original_without_repreparing(
    tmp_path, monkeypatch, mutation
):
    state = _evolution_case(tmp_path, monkeypatch)
    receipt = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )
    evidence_path = state.runtime / receipt["artifact_ref"]
    if mutation == "candidate":
        private = load_repository_module("retort_engine.secure_artifacts")
        evidence = private.read_private_json(evidence_path, allow_legacy=False)
        evidence["files"]["candidate.xcemp"] = base64.b64encode(state.original).decode()
        private.write_private_json(evidence_path, evidence)
    else:
        with get_session_factory()() as db:
            suggestion = db.get(EmployeeSuggestion, state.suggestion_id)
            if mutation == "receipt":
                payload = json.loads(suggestion.payload_json)
                payload["curator_handoff"]["source_record"]["source_sha256"] = "0" * 64
                suggestion.payload_json = json.dumps(payload)
            elif mutation == "approval":
                suggestion.approved_at = datetime(2025, 1, 1)
            elif mutation == "missing_approver":
                suggestion.approved_by_user_id = None
            elif mutation == "missing_time":
                suggestion.approved_at = None
            else:
                db.get(User, state.admin_id).is_admin = False
            db.commit()
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        approved_by, approved_at = row.approved_by_user_id, row.approved_at
    retained = evidence_path.read_bytes()
    with TestClient(state.app) as client:
        response = client.get(state.route + "/handoff")
        assert response.status_code == 409
        assert response.json()["detail"] in {
            "curator_handoff_unverified",
            "curator_approval_required",
        }
        for dispatch_now in (True, False):
            assert (
                client.post(
                    state.route + "/approve", json={"dispatch_now": dispatch_now}
                ).status_code
                == 400
            )
    assert evidence_path.read_bytes() == retained
    assert employee_autonomy_service.dispatch_pending_suggestions()["processed"] == 0
    with get_session_factory()() as db:
        assert db.query(EmployeeExecutionMetric).count() == 0
        assert db.get(EmployeeSuggestion, state.suggestion_id).status == "awaiting_host"
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert (row.approved_by_user_id, row.approved_at) == (approved_by, approved_at)


def test_candidate_integrity_still_rejects_wrong_identity_and_baseline(tmp_path, monkeypatch):
    state = _evolution_case(tmp_path, monkeypatch)
    with get_session_factory()() as db:
        record = db.get(EmployeeEvolutionRecord, state.record_id)
        with pytest.raises(CuratorCandidateDenied, match="employee_pack_source_integrity_failed"):
            _candidate_archive(state.artifact, "0" * 64, record)
        original = record.prompt_before
        record.prompt_before = "a different original prompt"
        with pytest.raises(CuratorCandidateDenied, match="employee_pack_baseline_changed"):
            _candidate_archive(state.artifact, hashlib.sha256(state.original).hexdigest(), record)
        record.prompt_before = original
        manifest = load_reviewed_duty_manifest(state.employee_id)
        manifest["id"] = "unapproved-employee"
        changed = tmp_path / "wrong-employee.xcemp"
        with zipfile.ZipFile(changed, "w") as archive:
            archive.writestr(f"{state.employee_id}/manifest.json", json.dumps(manifest))
        with pytest.raises(CuratorCandidateDenied, match="employee_pack_identity_mismatch"):
            _candidate_archive(changed, hashlib.sha256(changed.read_bytes()).hexdigest(), record)
    assert state.artifact.read_bytes() == state.original


def test_handoff_read_requires_real_admin_dependency(tmp_path, monkeypatch):
    state = _evolution_case(tmp_path, monkeypatch)
    state.app.dependency_overrides.pop(require_admin)
    state.app.dependency_overrides[get_current_user] = lambda: User(id=99, is_admin=False)
    with TestClient(state.app) as client:
        assert client.get(state.route + "/handoff").status_code == 403
    with get_session_factory()() as db:
        assert db.get(EmployeeSuggestion, state.suggestion_id).status == "pending"


def test_candidate_and_original_receipt_are_encrypted_without_plaintext_staging(
    tmp_path, monkeypatch
):
    state = _evolution_case(tmp_path, monkeypatch)
    write_bytes, write_text = Path.write_bytes, Path.write_text

    def guarded_bytes(path, data):
        assert path.name != "candidate.xcemp", "candidate must remain in memory before encryption"
        return write_bytes(path, data)

    def guarded_text(path, data, *args, **kwargs):
        assert path.name != "receipt.json", "private receipt must not be staged as plaintext"
        return write_text(path, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_bytes", guarded_bytes)
    monkeypatch.setattr(Path, "write_text", guarded_text)
    handoff = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )
    assert handoff["status"] == "awaiting_host" and handoff["ok"] is False
    artifact_path = state.runtime / handoff["artifact_ref"]
    envelope = json.loads(artifact_path.read_text())
    assert set(envelope) == {"schema", "ciphertext"}
    assert envelope["schema"] == "retort.private_json.encrypted/v1"
    private = load_repository_module("retort_engine.secure_artifacts")
    artifact = private.read_private_json(artifact_path, allow_legacy=False)
    assert set(artifact["files"]) == {"candidate.xcemp", "receipt.json"}
    original = json.loads(base64.b64decode(artifact["files"]["receipt.json"]))
    assert original["handoff"] == handoff
    assert original["source_pack"]["sha256"] == hashlib.sha256(state.original).hexdigest()
    assert execute_approved_evolution(state.suggestion_id, prepare=False) == handoff
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert row.approved_by_user_id == state.admin_id and row.approved_at is not None
        assert row.status == "awaiting_host"
        assert db.query(EmployeeExecutionMetric).count() == 0


@pytest.mark.parametrize("encryption_key", [None, "not-a-fernet-key"])
def test_candidate_is_not_published_when_private_encryption_is_unavailable(
    tmp_path, monkeypatch, encryption_key
):
    state = _evolution_case(tmp_path, monkeypatch)
    monkeypatch.delenv("MODSTORE_LLM_MASTER_KEY", raising=False)
    if encryption_key is None:
        monkeypatch.delenv("RETORT_ARTIFACT_MASTER_KEY")
    else:
        monkeypatch.setenv("RETORT_ARTIFACT_MASTER_KEY", encryption_key)
    denied = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )
    assert denied == {"ok": False, "error": "curator_candidate_not_verified"}
    assert not [path for path in (state.runtime / "retort-evidence").rglob("*") if path.is_file()]
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert row.status == "approved" and row.approved_by_user_id == state.admin_id
        assert row.approved_at is not None
        assert "curator_handoff" not in json.loads(row.payload_json)
        assert db.query(EmployeeExecutionMetric).count() == 0


@pytest.mark.parametrize("defect", ["invalid_zip", "different_manifest"])
def test_in_memory_candidate_readback_still_rejects_unbound_archive(tmp_path, monkeypatch, defect):
    state = _evolution_case(tmp_path, monkeypatch)

    def corrupt(*args):
        candidate, manifest = _candidate_archive(*args)
        if defect == "invalid_zip":
            candidate = b"invalid candidate archive"
        else:
            manifest = {**manifest, "name": "a different candidate"}
        return candidate, manifest

    monkeypatch.setattr("modstore_server.employee_evolution_dispatch._candidate_archive", corrupt)
    denied = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )
    assert denied == {"ok": False, "error": "candidate_archive_readback_failed"}
    assert not [path for path in (state.runtime / "retort-evidence").rglob("*") if path.is_file()]
    with get_session_factory()() as db:
        assert db.get(EmployeeSuggestion, state.suggestion_id).status == "approved"
        assert db.query(EmployeeExecutionMetric).count() == 0


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("PRIVATE internal database detail", "curator_handoff_unverified"),
        ({"detail": "PRIVATE internal candidate"}, "curator_handoff_unverified"),
        ("curator_approval_required", "curator_approval_required"),
        ("evolution_record_mismatch", "evolution_record_mismatch"),
    ],
)
def test_handoff_read_exposes_only_controlled_errors(
    tmp_path, monkeypatch, caplog, error, expected
):
    state = _evolution_case(tmp_path, monkeypatch)

    def unavailable(suggestion_id, *, prepare):
        assert suggestion_id == state.suggestion_id and prepare is False
        return {"ok": False, "error": error}

    monkeypatch.setattr(
        "modstore_server.employee_evolution_dispatch.execute_approved_evolution", unavailable
    )
    with TestClient(state.app) as client:
        response = client.get(state.route + "/handoff")
    assert response.status_code == 409 and response.json() == {"detail": expected}
    assert "PRIVATE" not in response.text + caplog.text
    records = [
        record
        for record in caplog.records
        if record.message == "Employee evolution handoff unavailable"
    ]
    assert records and records[-1].suggestion_id == state.suggestion_id
    assert records[-1].reason_code == expected
    with get_session_factory()() as db:
        assert db.get(EmployeeSuggestion, state.suggestion_id).status == "pending"
        assert db.query(EmployeeExecutionMetric).count() == 0


def test_verified_handoff_read_keeps_original_business_fields_without_private_diagnostics(
    tmp_path, monkeypatch, caplog
):
    state = _evolution_case(tmp_path, monkeypatch)
    receipt = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )

    def with_diagnostics(suggestion_id, *, prepare):
        assert suggestion_id == state.suggestion_id and prepare is False
        verified = execute_approved_evolution(suggestion_id, prepare=prepare)
        return {
            **verified,
            "error": "PRIVATE original exception",
            "traceback": "PRIVATE internal stack",
            "debug": {"detail": "PRIVATE diagnostic context"},
        }

    monkeypatch.setattr(
        "modstore_server.employee_evolution_dispatch.execute_approved_evolution", with_diagnostics
    )
    with TestClient(state.app) as client:
        response = client.get(state.route + "/handoff")
    assert response.status_code == 200 and response.json() == receipt
    assert "PRIVATE" not in response.text + caplog.text
    assert execute_approved_evolution(state.suggestion_id, prepare=False) == receipt
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert row.status == "awaiting_host" and row.approved_by_user_id == state.admin_id
        assert row.approved_at.isoformat() == receipt["source_record"]["approved_at"]
        assert db.query(EmployeeExecutionMetric).count() == 0
    assert state.artifact.read_bytes() == state.original


@pytest.mark.parametrize(
    "defect",
    [
        "source_record",
        "host_task_fields",
        "artifact_ref",
        "signature_status",
        "completed",
        "signed",
        "different_suggestion",
        "different_endpoint",
        "unreviewed_source",
    ],
)
def test_handoff_read_rejects_incomplete_or_changed_public_contract(
    tmp_path, monkeypatch, caplog, defect
):
    state = _evolution_case(tmp_path, monkeypatch)
    receipt = employee_autonomy_service.approve_suggestion(
        state.suggestion_id, approved_by_user_id=state.admin_id
    )
    changed = dict(receipt)
    if defect in {"source_record", "host_task_fields", "artifact_ref", "signature_status"}:
        del changed[defect]
    elif defect == "completed":
        changed.update(status="done", ok=True)
    elif defect == "signed":
        changed["signature_status"] = "signed"
    elif defect == "different_suggestion":
        changed["suggestion_id"] += 1
    elif defect == "different_endpoint":
        changed["management_endpoint"] = "/other/internal/endpoint"
    else:
        changed["business_input_status"] = "approved"
    changed["debug"] = "PRIVATE original diagnostic"

    def changed_contract(suggestion_id, *, prepare):
        assert suggestion_id == state.suggestion_id and prepare is False
        return changed

    monkeypatch.setattr(
        "modstore_server.employee_evolution_dispatch.execute_approved_evolution", changed_contract
    )
    with TestClient(state.app) as client:
        response = client.get(state.route + "/handoff")
    assert response.status_code == 409
    assert response.json() == {"detail": "curator_handoff_unverified"}
    assert "PRIVATE" not in response.text + caplog.text
    assert execute_approved_evolution(state.suggestion_id, prepare=False) == receipt
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert row.status == "awaiting_host" and row.approved_by_user_id == state.admin_id
        assert row.approved_at.isoformat() == receipt["source_record"]["approved_at"]
        assert db.query(EmployeeExecutionMetric).count() == 0


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("employee_pack_source_integrity_failed", "employee_pack_source_integrity_failed"),
        ("invalid_candidate_manifest", "invalid_candidate_manifest"),
        ("PRIVATE new rejection with internal details", "curator_candidate_not_verified"),
    ],
)
def test_candidate_rejection_preserves_known_codes_and_hides_unknown_details(
    tmp_path, monkeypatch, caplog, reason, expected
):
    state = _evolution_case(tmp_path, monkeypatch)

    def denied_candidate(*args):
        raise CuratorCandidateDenied(reason)

    monkeypatch.setattr(
        "modstore_server.employee_evolution_dispatch._candidate_archive", denied_candidate
    )
    with TestClient(state.app) as client:
        response = client.post(state.route + "/approve", json={"dispatch_now": True})
    assert response.status_code == 400 and response.json() == {"detail": expected}
    assert "PRIVATE" not in response.text + caplog.text
    with get_session_factory()() as db:
        row = db.get(EmployeeSuggestion, state.suggestion_id)
        assert row.status == "approved" and row.approved_by_user_id == state.admin_id
        assert row.approved_at is not None and "curator_handoff" not in json.loads(row.payload_json)
        assert db.query(EmployeeExecutionMetric).count() == 0
    assert state.artifact.read_bytes() == state.original


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ValueError("PRIVATE internal candidate"), "curator_candidate_not_verified"),
        (
            CuratorCandidateDenied("PRIVATE internal candidate"),
            "curator_candidate_not_verified",
        ),
        (
            CuratorCandidateDenied("invalid_employee_pack_archive"),
            "invalid_employee_pack_archive",
        ),
    ],
)
def test_candidate_denial_exposes_only_declared_error_codes(
    tmp_path, monkeypatch, caplog, error, expected
):
    state = _evolution_case(tmp_path, monkeypatch)

    def deny(*args):
        raise error

    monkeypatch.setattr("modstore_server.employee_evolution_dispatch._candidate_archive", deny)
    with TestClient(state.app) as client:
        response = client.post(state.route + "/approve", json={"dispatch_now": True})
    assert response.status_code == 400 and response.json() == {"detail": expected}
    assert "PRIVATE" not in response.text + caplog.text
    assert state.artifact.read_bytes() == state.original
    assert not [path for path in (state.runtime / "retort-evidence").rglob("*") if path.is_file()]
    with get_session_factory()() as db:
        suggestion = db.get(EmployeeSuggestion, state.suggestion_id)
        assert suggestion.status == "approved"
        assert "curator_handoff" not in json.loads(suggestion.payload_json)
        assert db.query(EmployeeExecutionMetric).count() == 0
