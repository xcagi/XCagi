"""Consulting report identity and pending-record correction through the installed entry."""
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
MOD_ID = "management-consulting-industry"


def test_consulting_closeout(tmp_path, monkeypatch):
    actor = SimpleNamespace(is_active=True, tenant_id=10, is_owner=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: actor)
    monkeypatch.setattr(construction_business, "enterprise_intelligence_scope",
                        lambda user: (f"tenant:{user.tenant_id}", user.is_owner))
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
            return client.post(f"{base}/{section}",
                               json={"code": code, "title": section, "data": data})

        def transition(section, code, revision, action="advance"):
            return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

        project = dict(customer_ref="C1", mandate="流程诊断", assignee="A1", due="2026-12-31")
        assert create("engagements", "P1", **project).status_code == 201
        assert create("engagements", "P2", **project).status_code == 201
        assert transition("engagements", "P1", 1).status_code == 200
        work = dict(project="P1", consultant="A1", work_date="2026-12-10",
                    hours="2.5", activity="访谈")
        report = dict(project="P1", version="v1", evidence_ref="E1", delivered="2026-12-10")
        assert create("time_entries", "T1", **work).status_code == 201
        first = create("reports", "R1", **report)
        assert first.status_code == 201
        assert create("reports", "R1", **report).json() == first.json()
        assert create("reports", "R2", **{**report, "version": "v2"}).status_code == 409
        assert create("reports", "R3", **{**report, "project": "P2"}).status_code == 201
        assert transition("reports", "R1", 2, "cancel").status_code == 409
        cancelled = transition("reports", "R1", 1, "cancel")
        assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
        assert transition("reports", "R1", 1, "cancel").json() == cancelled.json()
        assert transition("reports", "R1", 2).status_code == 409
        assert transition("time_entries", "T1", 1, "cancel").json()["stage"] == -1
        assert transition("engagements", "P1", 2).status_code == 409
        assert create("time_entries", "T2", **work).status_code == 201
        assert transition("time_entries", "T2", 1).status_code == 200
        assert transition("engagements", "P1", 2).status_code == 409
        assert create("reports", "R2", **report).status_code == 201
        assert transition("engagements", "P1", 2).status_code == 409
        assert transition("reports", "R2", 1).status_code == 200
        assert transition("reports", "R2", 2, "cancel").status_code == 409
        assert transition("time_entries", "T2", 2, "cancel").status_code == 409
        assert transition("engagements", "P1", 2).json()["stage"] == 2
        assert create("reports", "R4", **report).status_code == 409

    with open_client() as client:
        rows = client.get(base + "/reports").json()["records"]
        assert [(r["code"], r["stage"]) for r in rows] == [("R1", -1), ("R2", 1), ("R3", 0)]
        assert rows[0]["data"]["evidence_ref"] == "E1"
        rows = client.get(base + "/time_entries").json()["records"]
        assert [(r["code"], r["stage"]) for r in rows] == [("T1", -1), ("T2", 1)]
        actor.tenant_id = 20
        assert client.get(base + "/reports").json()["records"] == []
        actor.is_owner = False
        assert client.get(base + "/reports").status_code == 403
