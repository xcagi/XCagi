"""Accounting service period and evidence corrections through the installed entry."""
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
MOD_ID = "accounting-tax-services-industry"


def test_accounting_tax_service_closeout(tmp_path, monkeypatch):
    actor = SimpleNamespace(is_active=True, tenant_id=10, is_owner=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: actor)
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope",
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

        def transition(section, code, revision, action="advance"):
            return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

        period = dict(customer_ref="C1", ledger_ref="L1", start="2027-01-01", end="2027-02-01")
        first = create("periods", "P1", **period)
        assert first.status_code == 201
        assert create("periods", "P1", **period).json() == first.json()
        assert create("periods", "DUP", **period).status_code == 409
        assert create("periods", "P2", **{**period, "ledger_ref": "L2"}).status_code == 201
        assert transition("periods", "P1", 1).status_code == 200

        checklist = dict(period="P1", category="BANK", document_ref="D1", assignee="A1")
        receipt = dict(period="P1", service="REPORT", result_ref="R1", received="2027-02-01")
        for section, values in (("checklists", checklist), ("receipts", receipt)):
            assert create(section, "ORIGINAL", **values).status_code == 201
            assert create(section, "DUP", **values).status_code == 409
            assert create(section, "OTHER", **{**values, "period": "P2"}).status_code == 201
            assert transition(section, "ORIGINAL", 2, "cancel").status_code == 409
            cancelled = transition(section, "ORIGINAL", 1, "cancel")
            assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
            assert transition(section, "ORIGINAL", 1, "cancel").json() == cancelled.json()
            assert transition(section, "ORIGINAL", 2).status_code == 409

        assert transition("periods", "P1", 2).status_code == 409
        assert create("checklists", "NEW", **checklist).status_code == 201
        assert transition("checklists", "NEW", 1).status_code == 200
        assert transition("periods", "P1", 2).status_code == 409
        assert create("receipts", "NEW", **receipt).status_code == 201
        assert transition("periods", "P1", 2).status_code == 409
        assert transition("receipts", "NEW", 1).status_code == 200
        assert transition("checklists", "NEW", 2, "cancel").status_code == 409
        assert transition("receipts", "NEW", 2, "cancel").status_code == 409
        assert transition("periods", "P1", 2).json()["stage"] == 2
        assert create("receipts", "LATE", **receipt).status_code == 409

    with open_client() as client:
        for section in ("checklists", "receipts"):
            rows = client.get(f"{base}/{section}").json()["records"]
            assert [(r["code"], r["stage"]) for r in rows] == [
                ("NEW", 1), ("ORIGINAL", -1), ("OTHER", 0)
            ]
        actor.tenant_id = 20
        assert client.get(base + "/receipts").json()["records"] == []
        actor.is_owner = False
        assert client.get(base + "/receipts").status_code == 403
