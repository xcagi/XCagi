"""Park handover correction through the installed industry SDK routes."""

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.mod_sdk import construction_business as business

MOD = "industrial-park-services-industry"
MANIFEST = Path(__file__).resolve().parents[1] / "mods" / "industry" / MOD / "manifest.json"


def test_pending_inspection_correction(tmp_path, monkeypatch):
    assert validate_industry_manifest(MANIFEST) == []
    owner = ["tenant-1"]
    monkeypatch.setattr(business, "get_mod_context", lambda request: SimpleNamespace(mod_id=MOD))
    monkeypatch.setattr(business, "get_logged_in_user", lambda request: object())
    monkeypatch.setattr(business, "enterprise_intelligence_scope", lambda user: (owner[0], True))
    monkeypatch.setattr(
        business,
        "owner_workspace",
        lambda mid, owner_id: SimpleNamespace(
            file_path=lambda name: tmp_path / owner_id / mid / name
        ),
    )
    app = FastAPI()
    business.register_workspace_routes(app, MOD, MANIFEST, config_key="public_service_workspace")
    prefix = f"/api/mod/{MOD}/workspace"
    with TestClient(app) as client:

        def create(section, code, data):
            return client.post(
                f"{prefix}/{section}", json={"code": code, "title": code, "data": data}
            )

        def move(section, code, action, revision):
            return client.patch(f"{prefix}/{section}/{code}/{action}", json={"revision": revision})

        space = {"building": "A", "floor": "1", "area": "80", "usage": "办公"}
        lease = {
            "space": "S1",
            "tenant": "T1",
            "contract_ref": "C1",
            "start": "2026-12-01T09:00:00+08:00",
            "end": "2026-12-10T09:00:00+08:00",
        }
        receipt = {"lease": "L1", "checklist": "wrong", "result": "待修正", "released": "2026-12-10"}
        assert create("spaces", "S1", space).status_code == 201
        assert create("leases", "L1", lease).status_code == 201
        assert create("inspections", "I1", receipt).status_code == 201
        assert move("leases", "L1", "cancel", 1).status_code == 409
        assert move("leases", "L1", "advance", 1).json()["stage"] == 1
        corrected = {**receipt, "checklist": "correct", "result": "通过"}
        assert create("inspections", "I2", corrected).status_code == 409
        assert move("leases", "L1", "advance", 2).status_code == 409
        assert move("inspections", "I1", "cancel", 2).status_code == 409
        cancelled = move("inspections", "I1", "cancel", 1)
        assert cancelled.status_code == 200
        assert cancelled.json()["stage"] == -1
        assert move("inspections", "I1", "cancel", 1).json() == cancelled.json()
        assert create("leases", "L2", lease).status_code == 409
        assert move("leases", "L1", "advance", 2).status_code == 409
        assert create("inspections", "I2", corrected).status_code == 201
        assert move("inspections", "I2", "advance", 1).json()["stage"] == 1
        assert move("inspections", "I2", "cancel", 2).status_code == 409
        assert move("leases", "L1", "advance", 2).json()["stage"] == 2
        rows = client.get(prefix + "/inspections").json()["records"]
        assert [(row["code"], row["stage"]) for row in rows] == [("I1", -1), ("I2", 1)]
        owner[0] = "tenant-2"
        assert client.get(prefix + "/inspections").json()["records"] == []
        assert move("inspections", "I1", "cancel", 1).status_code == 404
        owner[0] = "tenant-1"
    with TestClient(app) as reopened:
        assert reopened.get(prefix + "/inspections").json()["records"] == rows
        assert reopened.get(prefix + "/leases").json()["records"][0]["stage"] == 2
