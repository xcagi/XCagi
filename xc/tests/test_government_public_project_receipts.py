"""Government project voucher uniqueness and corrections through the installed entry."""

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.auth import dependencies
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from tests.fixtures.industry_entry import installed_entry

MID = "government-public-service-industry"
ROOT = Path(__file__).resolve().parents[1]


def test_project_voucher_correction_and_archive(tmp_path, monkeypatch):
    user = SimpleNamespace(id=17, is_active=True)
    tenant = ["tenant:17"]
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: (tenant[0], True)
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)
    app = FastAPI()

    @app.middleware("http")
    async def attach_context(request, call_next):
        request.state.mod_context = ModContext(mod_id=MID)
        return await call_next(request)

    installed_entry(ROOT / "mods/industry" / MID, MID).register_fastapi_routes(app, MID)
    client = TestClient(app)
    base = f"/api/mod/{MID}/workspace"

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json={"code": code, "title": code, "data": data})

    def expense(code, amount, voucher="V1", project="P1"):
        return create(
            "milestones",
            code,
            project=project,
            amount=amount,
            voucher_ref=voucher,
            delivered="2026-12-09",
        )

    def evidence(code, milestone):
        return create(
            "acceptance",
            code,
            milestone=milestone,
            evidence_ref=code,
            reviewer="R1",
            received="2026-12-09",
        )

    def change(section, code, action, revision):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    for code in ("P1", "P2"):
        assert (
            create(
                "projects", code, department="D1", assignee="R1", budget_ref="B1", budget="100.00"
            ).status_code
            == 201
        )
    assert expense("M1", "60.00").status_code == 201
    assert expense("M1", "60.00").status_code == 201
    assert expense("DUP", "10.00").status_code == 409
    assert expense("OVER", "40.01", "V2").status_code == 409
    # Different projects may legitimately reference the same original voucher.
    assert expense("OTHER", "10.00", project="P2").status_code == 201

    assert evidence("A1", "M1").status_code == 201
    assert change("milestones", "M1", "cancel", 1).status_code == 409
    assert change("acceptance", "A1", "cancel", 1).json()["stage"] == -1
    assert change("acceptance", "A1", "cancel", 1).json()["stage"] == -1
    assert change("milestones", "M1", "cancel", 1).json()["stage"] == -1
    # Original idempotency preserves the cancelled record; a new code is required.
    assert expense("M1", "60.00").json()["stage"] == -1
    assert expense("M2", "100.00").status_code == 201
    assert expense("OVER2", "0.01", "V3").status_code == 409
    assert change("milestones", "M2", "advance", 1).json()["stage"] == 1
    assert change("milestones", "M2", "cancel", 2).status_code == 409
    assert change("milestones", "M2", "advance", 2).status_code == 409
    assert evidence("A2", "M2").status_code == 201
    assert evidence("A3", "M2").status_code == 409
    assert change("acceptance", "A2", "cancel", 1).json()["stage"] == -1
    assert evidence("A4", "M2").status_code == 201
    assert change("acceptance", "A4", "advance", 1).json()["stage"] == 1
    assert change("acceptance", "A4", "cancel", 2).status_code == 409
    assert change("milestones", "M2", "advance", 2).json()["stage"] == 2
    assert change("projects", "P1", "advance", 1).json()["stage"] == 1
    assert change("projects", "P1", "advance", 2).json()["stage"] == 2
    rows = client.get(
        f"{base}/milestones", params={"ref_field": "project", "ref_code": "P1"}
    ).json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {"M1": -1, "M2": 2}
    tenant[0] = "tenant:18"
    assert client.get(f"{base}/milestones").json()["records"] == []
