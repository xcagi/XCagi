"""The bundled bridge preserves local evidence when external CRM delivery is unavailable."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services import user_cs_pipeline as pipelines
from app.infrastructure.mods.mod_manager import import_mod_backend_py

MOD = "xcagi-customer-service-bridge"
PREFIX = f"/api/mod/{MOD}/user-cs/crm"


@pytest.fixture
def crm_client(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipelines, "_pipeline_roots", lambda: [tmp_path])

    def forbid_network(*args, **kwargs):
        pytest.fail("the bundled CRM has no external transport")

    monkeypatch.setattr("socket.socket.connect", forbid_network)
    app = FastAPI()
    package = Path(__file__).resolve().parents[2] / "mods" / "bridge" / MOD
    import_mod_backend_py(str(package), MOD, "blueprints").register_fastapi_routes(app, MOD)
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("operation", ["push", "pull"])
@pytest.mark.parametrize("existing", [False, True], ids=["absent", "existing"])
def test_external_crm_requires_delivery_and_preserves_its_original(
    crm_client, tmp_path, operation, existing
):
    uid = 7643
    record = tmp_path / f"{uid}.json"
    if existing:
        pipelines.save_pipeline(
            {
                "market_user_id": uid,
                "stage": "quoted",
                "external_crm_last_at": "previous-push",
                "external_crm_last_error": "original push receipt",
                "external_crm_last_pull_at": "previous-pull",
                "external_crm_last_pull_error": "original pull receipt",
            }
        )
    before = record.read_bytes() if existing else None
    response = crm_client.post(
        f"{PREFIX}/{operation}-external", json={"market_user_id": uid, "username": "local-fixture"}
    )
    assert response.status_code == 200, response.text
    unchanged = record.read_bytes() == before if existing else not record.exists()
    payload = response.json()
    details = payload.get("data", {})
    assert payload["success"] is False, {
        "reported_push": details.get("pushed"),
        "reported_pull": details.get("pulled"),
        "source_unchanged": unchanged,
    }
    assert unchanged
    assert "CRM" in payload["error"]
    assert not payload.get("data", {}).get("pushed")
    assert not payload.get("data", {}).get("pulled")


def test_local_crm_sync_still_commits_its_own_record(crm_client):
    uid = 7645
    response = crm_client.post(f"{PREFIX}/sync", json={"market_user_id": uid})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    persisted = pipelines.load_pipeline(uid)
    assert payload["data"]["pipeline"] == persisted
    assert persisted["crm_funnel_synced_at"]
    assert payload["data"]["crm"]["synced_at"] == persisted["crm_funnel_synced_at"]
    assert not persisted.get("external_crm_last_at")
    assert not persisted.get("external_crm_last_pull_at")
