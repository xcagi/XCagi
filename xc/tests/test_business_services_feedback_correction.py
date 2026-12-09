"""Enterprise service feedback correction through the installed industry entry."""

from concurrent.futures import ThreadPoolExecutor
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
MOD_ID = "business-services-industry"


def test_feedback_correction_and_independent_delivery_closeout(tmp_path, monkeypatch):
    user = SimpleNamespace(id=17, is_active=True)
    tenant = ["tenant:17"]
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: (tenant[0], True)
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)
    root = ROOT / "mods/industry" / MOD_ID
    assert not validate_industry_manifest(root / "manifest.json")
    base = f"/api/mod/{MOD_ID}/workspace"

    def open_client():
        module = installed_entry(root, MOD_ID)
        app = FastAPI()

        @app.middleware("http")
        async def context(request, call_next):
            request.state.mod_context = ModContext(mod_id=MOD_ID)
            return await call_next(request)

        module.register_fastapi_routes(app, MOD_ID)
        return TestClient(app)

    client = open_client()

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json={"code": code, "title": code, "data": data})

    def transition(section, code, revision, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    def feedback(code, delivery="D1", evidence="R1", response="待纠正"):
        return create(
            "feedback", code, delivery=delivery, evidence_ref=evidence,
            response=response, received="2027-01-11",
        )

    assert create(
        "engagements", "E", customer_ref="C", contract_ref="CT", scope="S", assignee="A"
    ).status_code == 201
    assert transition("engagements", "E", 1).status_code == 200
    for delivery in ("D1", "D2"):
        assert create(
            "deliverables", delivery, engagement="E", deliverable="报告", due="2027-01-10"
        ).status_code == 201
        assert transition("deliverables", delivery, 1).status_code == 200

    assert feedback("BAD").status_code == 201
    assert feedback("BAD").status_code == 201
    assert feedback("DUP").status_code == 409
    assert transition("feedback", "BAD", 2, "cancel").status_code == 409
    cancelled = transition("feedback", "BAD", 1, "cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["stage"] == -1
    assert transition("feedback", "BAD", 1, "cancel").json() == cancelled.json()
    assert transition("feedback", "BAD", 2).status_code == 409
    assert transition("deliverables", "D1", 2).status_code == 409
    assert feedback("GOOD", response="已纠正").status_code == 201
    # A source reference may be reused by a different delivery.
    assert feedback("OTHER", delivery="D2").status_code == 201
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda code: feedback(code, evidence="R2"), ["A", "B"]))
    assert sorted(result.status_code for result in results) == [201, 409]
    winner = next(result.json()["code"] for result in results if result.status_code == 201)
    assert transition("feedback", "GOOD", 1).status_code == 200
    assert transition("feedback", "GOOD", 2, "cancel").status_code == 409
    assert transition("deliverables", "D1", 2).status_code == 409
    assert transition("feedback", winner, 1).status_code == 200
    assert transition("deliverables", "D1", 2).status_code == 200
    assert transition("engagements", "E", 2).status_code == 409
    assert transition("feedback", "OTHER", 1).status_code == 200
    assert transition("deliverables", "D2", 2).status_code == 200
    assert transition("engagements", "E", 2).status_code == 200
    rows = client.get(f"{base}/feedback").json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {
        "BAD": -1, "GOOD": 1, "OTHER": 1, winner: 1
    }
    with open_client() as reopened:
        assert reopened.get(f"{base}/feedback").json()["records"] == rows
        tenant[0] = "tenant:18"
        assert reopened.get(f"{base}/feedback").json()["records"] == []
        tenant[0] = "tenant:17"
        assert reopened.get(f"{base}/feedback").json()["records"] == rows
