"""Exercise a signed PMS installation using HTTP, tenant sessions and durable records."""

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models import Permission, Role
from app.db.models.tenant import Tenant
from app.db.models.user import Session as LoginSession
from app.db.models.user import User
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.infrastructure.mods.mod_auth import ModContextMiddleware
from app.mod_sdk.mods_bus import import_mod_backend_py

MOD = "xcagi-pms"
BASE = f"/api/mod/{MOD}/workspace"
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD

PROJECT = {"name": "新仓启用", "manager": "张经理", "start_on": "2026-12-01", "due_on": "2026-12-30"}
MILESTONE = {
    "project_id": "P1", "title": "盘点上线", "owner": "陈主管",
    "due_on": "2026-12-25", "acceptance_criteria": "三张报表核对一致",
}
TASK = {"milestone_id": "M1", "title": "对账", "assignee": "王会计", "due_on": "2026-12-23"}
RECEIPT = {"task_id": "T1", "title": "核对签收", "evidence_ref": "SIGNED-001"}


@pytest.fixture
def installation(mod_accounts, signed_runtime_mod, monkeypatch):
    with mod_accounts.sessions.begin() as db:
        for uid in (1, 2):
            db.get(Tenant, uid).owner_user_id = uid
            db.query(LoginSession).filter_by(user_id=uid).one().entitled_mod_ids_json = json.dumps([MOD])
    root = signed_runtime_mod.install(mod_id=MOD, source=SOURCE, owner="")
    mark_runtime_loaded(MOD, mods_root=str(signed_runtime_mod.root), api_registered=True)
    # This test mounts the installed entry itself instead of starting the desktop's ModManager.
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.ensure_mod_api_ready", lambda *a, **k: True)
    return root


def client_for(root, uid=1):
    entry = import_mod_backend_py(str(root), MOD, "blueprints")
    app = FastAPI()
    app.add_middleware(ModContextMiddleware)
    entry.register_fastapi_routes(app, MOD)
    client = TestClient(app)
    client.cookies.set("session_id", f"mod-session-{uid}")
    return client


def create(client, kind, code, fields, expected=201):
    reply = client.post(f"{BASE}/{kind}", json={"code": code, "data": fields})
    assert reply.status_code == expected, reply.text
    return reply.json()


def advance(client, kind, code, revision, expected=200):
    reply = client.patch(f"{BASE}/{kind}/{code}/advance", json={"revision": revision})
    assert reply.status_code == expected, reply.text
    return reply.json()


def test_project_lifecycle_keeps_evidence_after_restart(installation):
    with client_for(installation) as client:
        manifest = client.get(BASE)
        assert manifest.status_code == 200, manifest.text
        assert {entity["id"] for entity in manifest.json()["entities"]} == {
            "projects", "milestones", "tasks", "acceptances",
        }
        create(client, "projects", "P1", PROJECT)
        advance(client, "projects", "P1", 1)
        create(client, "milestones", "M1", MILESTONE)
        advance(client, "milestones", "M1", 1)
        create(client, "tasks", "T1", TASK)
        advance(client, "tasks", "T1", 1)
        receipt = create(client, "acceptances", "R1", RECEIPT)
        assert create(client, "acceptances", "R1", RECEIPT) == receipt
        create(client, "acceptances", "R1", {**RECEIPT, "evidence_ref": "DIFFERENT"}, 409)
        verified = advance(client, "acceptances", "R1", 1)
        assert verified["status"] == "verified" and verified["revision"] == 2
        assert verified["verification"]["verified_by"] == 1 and verified["verification"]["verified_at"]
        assert advance(client, "tasks", "T1", 2)["status"] == "done"
        assert advance(client, "milestones", "M1", 2)["status"] == "accepted"
        assert advance(client, "projects", "P1", 2)["status"] == "closed"

    with client_for(installation) as reopened:
        assert reopened.get(BASE + "/projects").json()["records"][0]["status"] == "closed"
        assert reopened.get(BASE + "/acceptances").json()["records"] == [verified]
        create(reopened, "milestones", "M2", MILESTONE, 409)
        create(reopened, "tasks", "T2", TASK, 409)
        create(reopened, "acceptances", "R2", RECEIPT, 409)


def test_empty_or_unfinished_scope_cannot_close(installation):
    with client_for(installation) as client:
        create(client, "projects", "P1", PROJECT)
        assert advance(client, "projects", "P1", 1)["revision"] == 2
        advance(client, "projects", "P1", 1, 409)
        advance(client, "projects", "P1", 2, 409)
        create(client, "milestones", "M1", MILESTONE)
        advance(client, "milestones", "M1", 1)
        advance(client, "milestones", "M1", 2, 409)
        create(client, "tasks", "T1", TASK)
        advance(client, "tasks", "T1", 1)
        advance(client, "tasks", "T1", 2, 409)
        for code in ("R1", "R2"):
            create(client, "acceptances", code, RECEIPT)
        advance(client, "acceptances", "R1", 1)
        advance(client, "tasks", "T1", 2, 409)
        advance(client, "milestones", "M1", 2, 409)
        advance(client, "projects", "P1", 2, 409)
        advance(client, "acceptances", "R2", 1)
        assert advance(client, "tasks", "T1", 2)["status"] == "done"


def test_project_schedule_and_reference_validation(installation):
    with client_for(installation) as client:
        create(client, "projects", "bad", {**PROJECT, "start_on": "2027-01-01"}, 422)
        create(client, "milestones", "orphan", MILESTONE, 422)
        create(client, "projects", "P1", PROJECT)
        create(client, "milestones", "early", {**MILESTONE, "due_on": "2026-11-30"}, 422)
        create(client, "milestones", "late", {**MILESTONE, "due_on": "2027-01-01"}, 422)
        create(client, "milestones", "M1", MILESTONE)
        advance(client, "milestones", "M1", 1, 422)
        create(client, "tasks", "late", {**TASK, "due_on": "2026-12-28"}, 422)
        create(client, "tasks", "T1", TASK)
        advance(client, "tasks", "T1", 1, 422)
        assert [r["code"] for r in client.get(BASE + "/tasks").json()["records"]] == ["T1"]


def test_tenant_owner_and_live_entitlement(installation, mod_accounts):
    with client_for(installation, 1) as owner, client_for(installation, 2) as other:
        create(owner, "projects", "P1", PROJECT)
        assert other.get(BASE + "/projects").json()["records"] == []
        create(other, "milestones", "foreign", MILESTONE, 422)
        advance(other, "projects", "P1", 1, 404)
        create(other, "projects", "P1", {**PROJECT, "name": "独立项目"})
        assert owner.get(BASE + "/projects").json()["records"][0]["data"] == PROJECT
        assert owner.get(BASE, headers={"X-XCAGI-Active-Mod-Id": "xcagi-crm"}).status_code == 403
        with mod_accounts.sessions.begin() as db:
            db.query(LoginSession).filter_by(user_id=1).one().entitled_mod_ids_json = "[]"
            db.get(User, 2).tenant_id = 1
        create(owner, "projects", "revoked", PROJECT, 403)
        assert other.get(BASE).status_code == 403
        owner.cookies.clear()
        assert owner.get(BASE).status_code in (401, 403)


def grant_viewer(mod_accounts):
    with mod_accounts.sessions.begin() as db:
        view = Permission(code="project.view", name="查看项目")
        role = Role(name="tenant:1:project-coordinator", permissions=[view])
        db.add(role)
        member = db.get(User, 2)
        member.tenant_id = 1
        member.role = role.name
        db.query(LoginSession).filter_by(user_id=2).one().tenant_id = 1


def test_licensed_member_read_and_write_follow_live_role_grants(installation, mod_accounts):
    grant_viewer(mod_accounts)
    with client_for(installation, 1) as owner, client_for(installation, 2) as member:
        project = create(owner, "projects", "P1", PROJECT)
        assert member.get(BASE).json()["can_edit"] is False
        assert member.get(BASE + "/projects").json()["records"] == [project]
        advance(member, "projects", "P1", 1, 403)
        with mod_accounts.sessions.begin() as db:
            role = db.query(Role).filter_by(name="tenant:1:project-coordinator").one()
            role.permissions.append(Permission(code="project.edit", name="编辑项目"))
        assert member.get(BASE).json()["can_edit"] is True
        assert advance(member, "projects", "P1", 1)["status"] == "active"
        with mod_accounts.sessions.begin() as db:
            role = db.query(Role).filter_by(name="tenant:1:project-coordinator").one()
            role.permissions = []
        assert member.get(BASE).status_code == 403


def test_readonly_progress_counts_the_selected_project_from_live_records(installation, mod_accounts):
    grant_viewer(mod_accounts)
    url = BASE + "/projects/P1/progress"
    past_project = {**PROJECT, "start_on": "2000-01-01", "due_on": "2000-03-31"}
    past_milestone = {**MILESTONE, "due_on": "2000-03-15"}
    past_task = {**TASK, "due_on": "2000-03-01"}
    zero = {"total": 0, "completed": 0, "overdue": 0}
    with client_for(installation) as owner, client_for(installation, 2) as viewer:
        assert viewer.get(url).status_code == 404
        for project in ("P1", "P2"):
            create(owner, "projects", project, past_project)
            advance(owner, "projects", project, 1)
        create(owner, "milestones", "other", {**past_milestone, "project_id": "P2"})
        create(owner, "tasks", "other", {**past_task, "milestone_id": "other"})
        initial = viewer.get(url).json()
        assert initial["as_of"] and initial["milestones"] == initial["tasks"] == zero
        create(owner, "milestones", "M1", past_milestone)
        advance(owner, "milestones", "M1", 1)
        create(owner, "tasks", "T1", past_task)
        overdue = {"total": 1, "completed": 0, "overdue": 1}
        pending = viewer.get(url).json()
        assert pending["milestones"] == pending["tasks"] == overdue
        advance(owner, "tasks", "T1", 1)
        create(owner, "acceptances", "R1", RECEIPT)
        advance(owner, "acceptances", "R1", 1)
        advance(owner, "tasks", "T1", 2)
        done = {"total": 1, "completed": 1, "overdue": 0}
        progress = viewer.get(url).json()
        assert progress["tasks"] == done and progress["milestones"] == overdue
        advance(owner, "milestones", "M1", 2)
        assert viewer.get(url).json()["milestones"] == done


def test_plan_edits_preserve_parent_links_schedule_and_change_history(installation):
    def edit(client, kind, code, revision, changes):
        return client.patch(
            f"{BASE}/{kind}/{code}/plan", json={"revision": revision, "changes": changes},
        )

    with client_for(installation) as client:
        create(client, "projects", "P1", PROJECT)
        advance(client, "projects", "P1", 1)
        create(client, "milestones", "M1", MILESTONE)
        advance(client, "milestones", "M1", 1)
        create(client, "tasks", "T1", TASK)
        advance(client, "tasks", "T1", 1)
        assert edit(client, "projects", "P1", 2, {"due_on": "2026-12-24"}).status_code == 409
        assert edit(client, "projects", "P1", 2, {"start_on": "2026-12-24"}).status_code == 409
        assert edit(client, "milestones", "M1", 2, {"due_on": "2026-12-22"}).status_code == 409
        assert edit(client, "tasks", "T1", 2, {"milestone_id": "M2"}).status_code == 422
        assert edit(client, "tasks", "T1", 2, {"due_on": "2026-12-26"}).status_code == 422
        update = {"assignee": "赵会计", "due_on": "2026-12-24"}
        saved = edit(client, "tasks", "T1", 2, update)
        assert saved.status_code == 200, saved.text
        row = saved.json()
        assert row["revision"] == 3 and row["status"] == "in_progress"
        assert row["data"] == {**TASK, **update}
        retry = edit(client, "tasks", "T1", 2, update)
        assert retry.status_code == 200 and retry.json() == row
        replay = create(client, "tasks", "T1", TASK)
        assert replay["data"] == row["data"] and replay["revision"] == 3
        create(client, "tasks", "T1", {**TASK, "title": "替换"}, 409)
        change = row["plan_change"]
        assert change["changed_by"] == 1 and change["changed_at"]
        assert change["before"] == {key: TASK[key] for key in update}
        assert change["after"] == update and change["revision"] == 3
        assert edit(client, "tasks", "T1", 2, {"assignee": "并发变更"}).status_code == 409
        create(client, "acceptances", "R1", RECEIPT)
        advance(client, "acceptances", "R1", 1)
        assert edit(client, "acceptances", "R1", 2, {"evidence_ref": "改写"}).status_code == 422
        advance(client, "tasks", "T1", 3)
        assert edit(client, "tasks", "T1", 4, {"assignee": "赵会计"}).status_code == 409

    with client_for(installation) as reopened:
        history = reopened.get(BASE + "/tasks/T1/plan-history")
        assert history.status_code == 200 and history.json() == {"changes": [change], "next_after": None}
        cursor = reopened.get(BASE + "/tasks/T1/plan-history", params={"after": 3})
        assert cursor.json()["changes"] == []
