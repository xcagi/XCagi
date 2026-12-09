"""Public facility defect and repair receipt correction through the installed entry."""

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.auth import dependencies
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from tests.fixtures.industry_entry import installed_entry

ROOT = Path(__file__).resolve().parents[1]
MOD_ID = "public-facility-operations-industry"


def test_public_facility_defect_and_receipt_closeout(tmp_path, monkeypatch):
    actor = SimpleNamespace(is_active=True, tenant_id=10, is_owner=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: actor)
    monkeypatch.setattr(
        construction_business,
        "enterprise_intelligence_scope",
        lambda user: (f"tenant:{user.tenant_id}", user.is_owner),
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)
    root = ROOT / "mods/industry" / MOD_ID
    assert validate_industry_manifest(root / "manifest.json") == []

    def open_client():
        app = FastAPI()

        @app.middleware("http")
        async def context(request, call_next):
            request.state.mod_context = ModContext(mod_id=MOD_ID)
            return await call_next(request)

        installed_entry(root, MOD_ID).register_fastapi_routes(app, MOD_ID)
        return TestClient(app)

    base = f"/api/mod/{MOD_ID}/workspace"
    with open_client() as client:

        def create(section, code, **data):
            return client.post(
                f"{base}/{section}", json={"code": code, "title": section, "data": data}
            )

        def advance(section, code, revision, action="advance"):
            return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

        defect = {
            "facility": "F1",
            "inspection_ref": "I1",
            "fault": "漏水",
            "reported": "2027-01-02",
        }
        first = create("defects", "D1", **defect)
        assert first.status_code == 201
        assert create("defects", "D1", **defect).json() == first.json()
        assert create("defects", "DUP", **defect).status_code == 409
        assert create("defects", "D2", **{**defect, "fault": "锈蚀"}).status_code == 201
        assert create("defects", "D3", **{**defect, "facility": "F2"}).status_code == 201
        assert create("defects", "D4", **{**defect, "inspection_ref": "I2"}).status_code == 201
        repair = {
            "defect": "D1",
            "technician": "T1",
            "work": "更换密封件",
            "hours": "2",
        }
        assert create("repairs", "W1", **repair).status_code == 201
        assert create("repairs", "W2", **repair).status_code == 409
        assert advance("defects", "D1", 1).status_code == 200
        assert advance("repairs", "W1", 1).status_code == 200
        evidence = {
            "repair": "W1",
            "reviewer": "R1",
            "acceptance_ref": "WRONG",
            "checked": "2027-01-03",
        }
        assert create("inspections", "E1", **evidence).status_code == 201
        assert create("inspections", "E2", **evidence).status_code == 409
        assert advance("repairs", "W1", 2).status_code == 409
        assert advance("inspections", "E1", 2, "cancel").status_code == 409
        cancelled = advance("inspections", "E1", 1, "cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["stage"] == -1
        assert advance("inspections", "E1", 1, "cancel").json() == cancelled.json()
        assert advance("inspections", "E1", 2).status_code == 409
        assert advance("repairs", "W1", 2).status_code == 409
        assert advance("defects", "D1", 2).status_code == 409
        assert create(
            "inspections", "E2", **{**evidence, "acceptance_ref": "CORRECT"}
        ).status_code == 201
        assert advance("repairs", "W1", 2).status_code == 409
        assert advance("inspections", "E2", 1).status_code == 200
        assert advance("inspections", "E2", 2, "cancel").status_code == 409
        assert advance("repairs", "W1", 2).status_code == 200
        assert advance("defects", "D1", 2).status_code == 200

    with open_client() as client:
        rows = client.get(base + "/inspections").json()["records"]
        assert [(row["code"], row["stage"]) for row in rows] == [("E1", -1), ("E2", 1)]
        assert rows[0]["data"]["acceptance_ref"] == "WRONG"
        assert rows[1]["data"]["acceptance_ref"] == "CORRECT"
        assert client.get(base + "/repairs").json()["records"][0]["stage"] == 2
        actor.tenant_id = 20
        assert client.get(base + "/inspections").json()["records"] == []
        actor.is_owner = False
        assert client.get(base + "/inspections").status_code == 403
