"""Durable Agent file downloads through real SQLite sessions and the registered router."""

import hashlib
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application.agent_orchestrator.artifact_files import artifact_path, store_spreadsheet
from app.application.agent_orchestrator.run_models import AgentRun, artifact_from_dict
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.db.models.user import Session, User
from app.fastapi_routes.domains.agent import artifact_routes
from tests.test_application.test_authenticated_principal_propagation import (
    sessions as sessions,
)


@pytest.fixture
def delivery(sessions, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FHD_ALLOW_X_USER_ID_HEADER", "0")
    repo = SQLAlchemyAgentRunRepository(session_factory=sessions)
    run = AgentRun("71", "deliver original workbook", status="completed")
    run.metadata["runtime_context"] = {"tenant_id": "7"}
    workbook = Workbook()
    workbook.active.append(["actual workbook bytes", 42])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    content = output.getvalue()
    receipt = store_spreadsheet(
        run.run_id, content, name="result.xlsx", owner_user_id=71, tenant_id="7"
    )
    run.artifacts.append(artifact_from_dict(receipt))
    repo.save(run)
    # A new SQL engine/repository reads the saved receipt, never an in-memory run.
    original_engine = sessions.kw["bind"]
    original_engine.dispose()
    reopened_engine = create_engine(original_engine.url)
    reopened = SQLAlchemyAgentRunRepository(session_factory=sessionmaker(bind=reopened_engine))
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: reopened,
    )
    app = FastAPI()
    app.include_router(artifact_routes.router)
    with TestClient(app) as client:
        yield client, reopened, run, receipt, content
    reopened_engine.dispose()


def test_original_verified_bytes_download_after_sql_repository_restart(delivery):
    client, _repo, _run, receipt, content = delivery
    response = client.get(receipt["uri"], headers={"X-Session-ID": "valid"})
    assert response.status_code == 200
    assert response.content == content
    assert response.headers["x-artifact-sha256"] == hashlib.sha256(content).hexdigest()
    assert response.headers["x-artifact-size"] == str(len(content))
    assert response.headers["cache-control"] == "private, no-store"
    assert int(response.headers["content-length"]) == len(content)


def test_generated_office_links_reopen_both_same_name_versions(
    delivery, sessions, tmp_path, monkeypatch
):
    from app.application.tools.workflow_tools.documents import generate_office_document
    from app.domain.shared_services.kitten_ai_document import pickup
    from app.fastapi_routes.ai_kitten import router as kitten_router
    from app.fastapi_routes.domains.agent.route_support import request_runtime_context
    from tests.test_application.test_authenticated_principal_propagation import request

    client, repo, run, _, _ = delivery
    client.app.include_router(kitten_router)
    pickup_dir = tmp_path / "pickups"
    pickup_dir.mkdir()
    monkeypatch.setattr(pickup, "_CACHED_BASE", pickup_dir)
    context = request_runtime_context(request("valid"))

    def render(revision, _format):
        workbook = Workbook()
        workbook.active.append([revision])
        buffer = BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue(), "report.xlsx"

    versions = {}
    for revision in ("first", "second"):
        output = generate_office_document(
            {"user_request": revision, "output_format": "xlsx"},
            render,
            pickup.store_document_pickup,
            runtime_context={
                **context,
                "run_id": run.run_id,
                "node_id": revision,
                "step_id": revision,
                "call_id": revision,
                "input_sha256": hashlib.sha256(revision.encode()).hexdigest(),
            },
        )
        artifact = output["artifacts"][0]
        run.artifacts.append(artifact_from_dict(artifact))
        versions[output["download_url"]] = pickup.pop_document_pickup(output["pickup_token"])[0]
    repo.save(run)
    sessions.kw["bind"].dispose()
    reader = SQLAlchemyAgentRunRepository(session_factory=sessions)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: reader
    )
    assert len(versions) == len(set(versions.values())) == 2
    for _ in range(2):
        for url, expected in versions.items():
            response = client.get(url, headers={"X-Session-ID": "valid"})
            assert response.status_code == 200
            assert response.content == expected
            assert response.headers["x-artifact-sha256"] == hashlib.sha256(expected).hexdigest()


@pytest.mark.parametrize("field", ["owner_user_id", "tenant_id", "run_id", "uri"])
def test_download_rejects_receipt_rebound_to_another_scope(delivery, field):
    client, repo, run, receipt, _content = delivery
    artifact = run.artifacts[0]
    if field == "uri":
        artifact.uri = "/api/agent/runs/another-run/artifacts/another-file"
    else:
        artifact.metadata[field] = {"owner_user_id": "81", "tenant_id": "8", "run_id": "other"}[
            field
        ]
    repo.save(run)
    response = client.get(receipt["uri"], headers={"X-Session-ID": "valid"})
    assert response.status_code == 410


@pytest.mark.parametrize("scope", ["anonymous", "owner", "tenant", "revoked"])
def test_download_revalidates_current_identity_and_authorization(delivery, sessions, scope):
    client, _repo, _run, receipt, _content = delivery
    assert client.get(receipt["uri"], headers={"X-Session-ID": "valid"}).status_code == 200
    session_id = "valid"
    if scope == "owner":
        with sessions.begin() as db:
            db.get(User, 81).tenant_id = 7
        session_id = "other"
    elif scope == "tenant":
        with sessions.begin() as db:
            db.get(User, 71).tenant_id = 8
    elif scope == "revoked":
        with sessions.begin() as db:
            db.delete(db.query(Session).filter_by(session_id="valid").one())
    response = client.get(
        receipt["uri"], headers={} if scope == "anonymous" else {"X-Session-ID": session_id}
    )
    assert response.status_code == (401 if scope in {"anonymous", "revoked"} else 403)
    assert "x-artifact-sha256" not in response.headers


def test_download_rechecks_revoked_mod_entitlement(delivery, sessions):
    from app.infrastructure.auth.agent_principal import require_agent_principal
    from tests.test_application.test_authenticated_principal_propagation import request

    client, repo, _original, _receipt, content = delivery
    principal = require_agent_principal(request("valid", "synthetic-mod"), x_user_id=None)
    run = AgentRun("71", "mod-owned file", status="completed")
    run.metadata["runtime_context"] = {
        "tenant_id": "7",
        "_mod_authorization": principal.mod_authorization,
    }
    receipt = store_spreadsheet(run.run_id, content, owner_user_id=71, tenant_id="7")
    run.artifacts.append(artifact_from_dict(receipt))
    repo.save(run)
    headers = {"X-Session-ID": "valid", "X-XCAGI-Active-Mod-ID": "synthetic-mod"}
    assert client.get(receipt["uri"], headers=headers).status_code == 200
    with sessions.begin() as db:
        db.query(Session).filter_by(session_id="valid").one().entitled_mod_ids_json = "[]"
    assert client.get(receipt["uri"], headers=headers).status_code == 403
    assert client.get(receipt["uri"], headers={"X-Session-ID": "valid"}).status_code == 403


def test_download_rejects_file_replaced_after_original_verification(delivery):
    client, _repo, run, receipt, _content = delivery
    artifact_path(run.run_id, receipt["artifact_id"]).write_bytes(b"wrong result")
    response = client.get(receipt["uri"], headers={"X-Session-ID": "valid"})
    assert response.status_code == 410
    assert "x-artifact-sha256" not in response.headers


def test_download_rejects_expanded_file_without_returning_original_bytes(delivery):
    client, _repo, run, receipt, content = delivery
    with artifact_path(run.run_id, receipt["artifact_id"]).open("r+b") as stream:
        stream.truncate(16 * 1024 * 1024)
    response = client.get(receipt["uri"], headers={"X-Session-ID": "valid"})
    assert response.status_code == 410
    assert response.content != content
    assert "x-artifact-sha256" not in response.headers
    assert "x-artifact-size" not in response.headers


@pytest.mark.parametrize("expanded_mib", [0, 16, 64, 128])
def test_concurrent_download_and_receipt_readback_share_size_bound(delivery, expanded_mib):
    """Use native directory handles on each platform, never a simulated Windows reader."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.application.agent_orchestrator.artifact_files import (
        read_owned_run_file,
        read_verified_run_file,
    )

    client, repo, run, receipt, content = delivery
    before = repo.get(run.run_id).to_dict()
    if expanded_mib:
        with artifact_path(run.run_id, receipt["artifact_id"]).open("r+b") as stream:
            stream.truncate(expanded_mib * 1024 * 1024)
    ready = Barrier(4, timeout=30)

    def read(index):
        ready.wait()
        if index < 2:
            response = client.get(receipt["uri"], headers={"X-Session-ID": "valid"})
            if expanded_mib:
                assert response.status_code == 410
                assert "x-artifact-sha256" not in response.headers
                assert "x-artifact-size" not in response.headers
                assert response.json()["success"] is False
            else:
                assert response.status_code == 200
                assert response.content == content
                assert response.headers["x-artifact-sha256"] == hashlib.sha256(content).hexdigest()
                assert int(response.headers["content-length"]) == len(content)
                assert response.headers["cache-control"] == "private, no-store"
            return
        original = repo.get(run.run_id)
        artifact = original.artifacts[0]
        if index == 2:
            reader, args = read_owned_run_file, (original, artifact)
        else:
            reader, args = read_verified_run_file, (original.run_id, artifact.to_dict())
        if expanded_mib:
            with pytest.raises(ValueError, match="checksum"):
                reader(*args)
        else:
            assert reader(*args) == content

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, range(4)))
    assert repo.get(run.run_id).to_dict() == before
