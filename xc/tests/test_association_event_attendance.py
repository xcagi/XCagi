"""Association and social-work attendance correction through the installed industry entry."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.auth import dependencies
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from tests.fixtures.industry_entry import installed_entry

ROOT = Path(__file__).resolve().parents[1]
SOCIAL_MOD_ID = "social-work-service-industry"


@pytest.mark.parametrize("mod_id", ["association-social-organization-industry", SOCIAL_MOD_ID])
def test_attendance_correction_preserves_capacity_and_archival(tmp_path, monkeypatch, mod_id):
    user = SimpleNamespace(id=17, is_active=True)
    tenant = ["tenant:17"]
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: (tenant[0], True)
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)
    module = installed_entry(ROOT / "mods/industry" / mod_id, mod_id)
    app = FastAPI()

    @app.middleware("http")
    async def attach_context(request, call_next):
        request.state.mod_context = ModContext(mod_id=mod_id)
        return await call_next(request)

    module.register_fastapi_routes(app, mod_id)
    client = TestClient(app)
    base = f"/api/mod/{mod_id}/workspace"

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json={"code": code, "title": code, "data": data})

    def transition(section, code, revision, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    assert (
        create(
            "events", "E1", organizer="ORG", venue="V", capacity="1", scheduled="2027-05-02"
        ).status_code
        == 201
    )
    assert transition("events", "E1", 1).status_code == 200
    assert (
        create("enrollments", "B1", event="E1", participant="P1", consent_ref="C1").status_code
        == 201
    )

    def attendance(code, outcome):
        return create(
            "attendance",
            code,
            enrollment="B1",
            outcome=outcome,
            evidence_ref=code,
            recorded="2027-05-02",
        )

    if mod_id == SOCIAL_MOD_ID:
        assert attendance("BAD", "未到场").status_code == 201
        assert transition("attendance", "BAD", 1).status_code == 409
    assert transition("enrollments", "B1", 1).status_code == 200
    assert attendance("BAD", "未到场").status_code == 201
    assert attendance("GOOD", "已到场").status_code == 409
    assert transition("attendance", "BAD", 2, "cancel").status_code == 409
    cancelled = transition("attendance", "BAD", 1, "cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["stage"] == -1
    assert transition("attendance", "BAD", 1, "cancel").json() == cancelled.json()
    assert (
        create("enrollments", "B2", event="E1", participant="P2", consent_ref="C2").status_code
        == 409
    )
    assert transition("enrollments", "B1", 2).status_code == 409
    assert attendance("GOOD", "已到场").status_code == 201
    assert transition("enrollments", "B1", 2).status_code == 409
    assert transition("events", "E1", 2).status_code == 409
    assert transition("attendance", "GOOD", 1).status_code == 200
    assert transition("attendance", "GOOD", 2, "cancel").status_code == 409
    assert transition("enrollments", "B1", 2).status_code == 200
    assert transition("events", "E1", 2).status_code == 200
    rows = client.get(f"{base}/attendance").json()["records"]
    assert [(row["code"], row["stage"]) for row in rows] == [("BAD", -1), ("GOOD", 1)]
    tenant[0] = "tenant:18"
    assert client.get(f"{base}/attendance").json()["records"] == []
    tenant[0] = "tenant:17"
    assert client.get(f"{base}/attendance").json()["records"] == rows
    if mod_id == SOCIAL_MOD_ID:
        assert (
            create(
                "events", "E2", organizer="ORG", venue="V", capacity="1", scheduled="2027-05-03"
            ).status_code
            == 201
        )
        assert transition("events", "E2", 1).status_code == 200
        assert (
            create("enrollments", "B3", event="E2", participant="P3", consent_ref="C3").status_code
            == 201
        )
        assert (
            create(
                "attendance",
                "ERR",
                enrollment="B3",
                outcome="未到场",
                evidence_ref="ERR",
                recorded="2027-05-03",
            ).status_code
            == 201
        )
        assert transition("enrollments", "B3", 1, "cancel").status_code == 409
        assert transition("attendance", "ERR", 1, "cancel").status_code == 200
        assert (
            create("enrollments", "B4", event="E2", participant="P4", consent_ref="C4").status_code
            == 409
        )
        assert transition("enrollments", "B3", 1, "cancel").status_code == 200
        assert (
            create("enrollments", "B4", event="E2", participant="P4", consent_ref="C4").status_code
            == 201
        )
