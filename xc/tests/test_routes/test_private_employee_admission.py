from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def signed_entry(tmp_path, monkeypatch, trusted_actor):
    from app.application.agent_orchestrator import orchestrator, run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.db.models.user import Session
    from app.enterprise import mod_entitlements
    from app.infrastructure.mods import install_receipts
    from app.infrastructure.mods.package import ModPackage
    from app.mod_sdk.owner_workspace import owner_workspace
    from app.mod_sdk.private_employee_runtime import register_private_employee_routes

    mid = "private-reporting"
    actor = trusted_actor(role="admin")
    other = trusted_actor(role="admin", tenant_id=18)
    denied = trusted_actor(role="no-employee", permissions=[])
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repository)
    monkeypatch.setattr(orchestrator, "get_agent_run_repository", lambda: repository)
    monkeypatch.setattr(mod_entitlements, "_session_row_db_context", actor.factory)

    def grant(principal, enabled):
        with actor.factory.begin() as db:
            row = db.query(Session).filter_by(user_id=principal.user_id).one()
            row.market_user_id = principal.user_id
            row.entitled_mod_ids_json = json.dumps([mid] if enabled else [])

    for item in (actor, other, denied):
        grant(item, True)

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "work"))
    mods = tmp_path / "installed"
    mods.mkdir()
    owner = f"tenant:{actor.tenant_id}"
    key = Ed25519PrivateKey.generate()
    signing = tmp_path / "key.pem"
    signing.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    root_for = install_receipts._root
    monkeypatch.setattr(install_receipts, "_root", lambda given: root_for(given or str(mods)))
    source = tmp_path / "bundle"
    (source / "backend").mkdir(parents=True)
    manifest = {
        "id": mid,
        "name": "Delivered report",
        "version": "1.0.0",
        "scope": "private",
        "private_employee_runtime": {
            "sdk_version": 1,
            "employee_id": "signed-private-worker",
            "run_module": "worker",
        },
    }
    (source / "manifest.json").write_text(json.dumps(manifest))
    (source / "backend" / "worker.py").write_text(
        "from pathlib import Path\n"
        "async def run(payload, ctx):\n"
        '    workspace=Path(ctx["workspace_root"])\n'
        '    with (workspace/"runs.log").open("a") as stream: stream.write("run\\n")\n'
        '    target=workspace/"report.txt"\n'
        '    target.write_text(Path(payload["file_path"]).read_text()+" signed")\n'
        '    if payload.get("interrupt"): raise RuntimeError("post-write failure")\n'
        '    return {"ok":True,"output_path":str(target),"reported":payload.get("value"),"actor":ctx["user_id"]}\n'
    )
    package = ModPackage(str(source)).create_package(
        str(tmp_path / "packages"), include_signature=True, private_key=str(signing)
    )
    install_receipts.install_extracted(
        mods_root=str(mods),
        extracted_root=str(source),
        manifest=manifest,
        package_path=package,
        verify_signature=True,
        was_loaded=False,
        owner_scope=owner,
    )
    install_receipts.mark_runtime_loaded(mid, mods_root=str(mods), api_registered=True)
    app = FastAPI()
    register_private_employee_routes(app, mid)
    client = TestClient(app)
    base = f"/api/mod/{mid}/employee"
    return SimpleNamespace(
        client=client,
        base=base,
        actor=actor,
        other=other,
        denied=denied,
        repo=repository,
        grant=grant,
        root=owner_workspace(mid, owner_id=owner).root,
        installed=mods / mid,
    )


def upload(e):
    response = e.client.post(
        e.base + "/input", headers=e.actor.headers, files={"file": ("input.txt", b"original")}
    )
    assert response.status_code == 200, response.text
    return response.json()["file_path"]


def test_signed_employee_original_call_and_files(signed_entry):
    from app.infrastructure.tenant_scope import tenant_scope

    e = signed_entry
    file = upload(e)
    payload = {
        "file_path": file,
        "value": "issued",
        "user_id": 999,
        "owner_id": "elsewhere",
        "idempotency_key": "original",
    }
    first = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (
        body["success"]
        and body["data"]["reported"] == "issued"
        and body["data"]["actor"] == e.actor.user_id
    )
    assert (
        body["files"] == ["report.txt"]
        and e.client.get(
            e.base + "/files", headers=e.actor.headers, params={"path": "report.txt"}
        ).content
        == b"original signed"
    )
    replay = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload).json()
    assert (
        replay["deduplicated"]
        and replay["run_id"] == body["run_id"]
        and replay["data"] == body["data"]
        and replay["files"] == body["files"]
    )
    with tenant_scope(e.actor.tenant_id):
        run = e.repo.get(body["run_id"])
        assert len(run.steps) == len(run.tool_calls) == 1
        assert run.steps[0].params["employee_id"] == "signed-private-worker"
    assert (
        e.client.post(
            e.base + "/run", headers=e.actor.headers, json={**payload, "value": "changed"}
        ).status_code
        == 409
    )
    (e.root / "report.txt").write_text("different")
    changed = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload).json()
    assert (
        changed["execution_state"] == "unknown" and not changed["success"] and not changed["files"]
    )
    assert (e.root / "runs.log").read_text() == "run\n"


def test_signed_employee_rechecks_grant_install_and_file_owner(signed_entry):
    e = signed_entry
    file = upload(e)
    payload = {"file_path": file}
    first = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload)
    assert first.status_code == 200 and first.json()["success"], first.text
    assert e.client.post(e.base + "/run", headers=e.denied.headers, json=payload).status_code == 403
    assert e.client.post(e.base + "/run", headers=e.other.headers, json=payload).status_code == 403
    assert (
        e.client.get(
            e.base + "/files", headers=e.other.headers, params={"path": "report.txt"}
        ).status_code
        == 403
    )
    assert (
        e.client.post(
            e.base + "/run", headers=e.actor.headers, json={"file_path": "../elsewhere"}
        ).status_code
        == 403
    )
    e.grant(e.actor, False)
    assert e.client.post(e.base + "/run", headers=e.actor.headers, json=payload).status_code == 403
    assert (
        e.client.get(
            e.base + "/files", headers=e.actor.headers, params={"path": "report.txt"}
        ).status_code
        == 403
    )
    e.grant(e.actor, True)
    e.installed.rename(e.installed.with_name("uninstalled"))
    assert e.client.post(e.base + "/run", headers=e.actor.headers, json=payload).status_code == 409
    assert (
        e.client.get(
            e.base + "/files", headers=e.actor.headers, params={"path": "report.txt"}
        ).status_code
        == 409
    )
    assert (e.root / "runs.log").read_text() == "run\n"


def test_private_employee_never_retries_after_an_interrupted_effect(signed_entry):
    e = signed_entry
    payload = {"file_path": upload(e), "interrupt": True}
    first = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload)
    assert first.status_code == 200, first.text
    receipt = first.json()
    assert not receipt["success"] and receipt["execution_state"] == "unknown", receipt
    second = e.client.post(e.base + "/run", headers=e.actor.headers, json=payload).json()
    assert (
        second["run_id"] == receipt["run_id"] and second["deduplicated"] and not second["success"]
    )
    assert (e.root / "runs.log").read_text() == "run\n"


def test_entitlement_revoked_after_admission_cannot_reach_private_script(signed_entry, monkeypatch):
    from app.application.admin_control import employee_run

    e = signed_entry
    source = upload(e)
    publish = employee_run.publish_task_run

    def revoked_on_commit(**options):
        publication = publish(**options)
        e.grant(e.actor, False)
        return publication

    monkeypatch.setattr(employee_run, "publish_task_run", revoked_on_commit)
    response = e.client.post(e.base + "/run", headers=e.actor.headers, json={"file_path": source})
    assert response.status_code == 403, response.text
    assert not (e.root / "runs.log").exists()
