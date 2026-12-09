"""Exercise the installed quality Mod through authenticated host HTTP sessions."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.permission import DEFAULT_PERMISSIONS, Permission, Role
from app.db.models.user import Session as UserSession
from app.db.models.user import User
from app.infrastructure.mods.install_receipts import mark_runtime_loaded
from app.mod_sdk.mods_bus import import_mod_backend_py

MOD_ID = "xcagi-qms"
SOURCE = Path(__file__).resolve().parents[2] / "mods" / "system" / MOD_ID
INSPECTIONS = f"/api/mod/{MOD_ID}/inspections"


def grant(accounts, tenant, rights):
    with accounts.sessions.begin() as db:
        session = db.query(UserSession).filter_by(session_id=f"mod-session-{tenant}").one()
        session.entitled_mod_ids_json = json.dumps(rights)


@pytest.fixture
def host(mod_accounts, signed_runtime_mod):
    signed_runtime_mod.install(mod_id=MOD_ID, source=SOURCE, owner="")
    mark_runtime_loaded(MOD_ID, mods_root=str(signed_runtime_mod.root), api_registered=True)
    for tenant in (1, 2):
        grant(mod_accounts, tenant, [MOD_ID])
    entry = import_mod_backend_py(str(signed_runtime_mod.root / MOD_ID), MOD_ID, "blueprints")
    with mod_accounts.sessions.begin() as db:
        permissions = [
            Permission(**seed)
            for seed in DEFAULT_PERMISSIONS
            if seed["code"] in {"qms.view", "qms.edit"}
        ]
        db.add_all(permissions)
        for tenant in (1, 2):
            role = Role(name=f"tenant:{tenant}:quality", permissions=list(permissions))
            db.add(role)
            db.get(User, tenant).role = role.name

    def set_permissions(*codes):
        with mod_accounts.sessions.begin() as db:
            role = db.query(Role).filter_by(name="tenant:1:quality").one()
            role.permissions = db.query(Permission).filter(Permission.code.in_(codes)).all()

    def open_host(tenant=1):
        app = FastAPI()
        entry.register_fastapi_routes(app, MOD_ID)
        client = TestClient(app)
        client.cookies.set("session_id", f"mod-session-{tenant}")
        return client

    return open_host, set_permissions


def plan(**changes):
    return {
        "request_id": str(uuid4()),
        "stage": "incoming",
        "batch_no": "RM-031",
        "product": "标准垫圈",
        "standard": "表面无裂纹，内径 10±0.1 毫米",
        "lot_size": 100,
        "sample_size": 10,
        "accept_limit": 1,
    } | changes


def action(name, version, **fields):
    return {
        "request_id": str(uuid4()),
        "action": name,
        "expected_version": version,
        **fields,
    }


def record(client, body):
    response = client.post(INSPECTIONS, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def apply(client, path, body):
    response = client.post(path + "/actions", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_accept_limit_and_idempotent_receipts_survive_host_reopen(host):
    open_host, _ = host
    body = plan()
    inspect = action("inspect", 1, defective_qty=1, note="一件表面划痕")
    with open_host() as client:
        case = record(client, body)
        path = f"{INSPECTIONS}/{case['id']}"
        assert (case["status"], case["version"]) == ("pending", 1)
        assert record(client, body) == case
        assert client.post(INSPECTIONS, json=body | {"lot_size": 200}).status_code == 409
        passed = apply(client, path, inspect)
        assert (passed["status"], passed["version"], passed["defective_qty"]) == ("accepted", 2, 1)
        assert apply(client, path, inspect) == passed
        conflicting = client.post(path + "/actions", json=inspect | {"note": "异内容复用"})
        assert conflicting.status_code == 409
        assert len(passed["history"]) == 2
        assert (
            client.post(path + "/actions", json=action("contain", 2, note="成品冻结")).status_code
            == 409
        )

    with open_host() as reopened:
        assert reopened.get(path).json() == passed
        assert apply(reopened, path, inspect) == passed
        result = reopened.get(INSPECTIONS, params={"q": "RM-031", "status": "accepted"}).json()
        assert (result["total"], result["data"][0]["id"]) == (1, case["id"])
        assert reopened.get(INSPECTIONS, params={"status": "pending"}).json()["total"] == 0


def test_nonconformance_correction_and_failed_verification_are_audited(host):
    open_host, _ = host
    with open_host() as client:
        case = record(client, plan(stage="process"))
        path = f"{INSPECTIONS}/{case['id']}"
        write = path + "/actions"
        assert client.post(write, json=action("contain", 1, note="提前隔离")).status_code == 409
        inspect = action("inspect", 1, defective_qty=2, note="两件孔径超差")
        fail = apply(client, path, inspect)
        ncr = fail["ncr_no"]
        assert ncr and fail["status"] == "nonconforming"
        found = client.get(INSPECTIONS, params={"q": ncr, "status": "nonconforming"}).json()
        assert (found["total"], found["data"][0]["id"]) == (1, case["id"])
        premature = client.post(
            write, json=action("verify", 2, effective=True, disposition="scrap", note="跳步")
        )
        assert premature.status_code == 409
        assert client.post(write, json=action("contain", 1, note="旧版本")).status_code == 409
        contain = action("contain", 2, note="隔离本批次")
        assert apply(client, path, contain)["status"] == "contained"
        first = action("correct", 3, root_cause="定位偏差", corrective_action="校正夹具")
        assert apply(client, path, first)["status"] == "awaiting_verification"
        failed = action("verify", 4, effective=False, note="复测仍超差")
        assert client.post(write, json=failed | {"disposition": "scrap"}).status_code == 422
        returned = apply(client, path, failed)
        assert returned["status"] == "contained" and returned["disposition"] is None
        second = action("correct", 5, root_cause="夹具松动", corrective_action="更换夹具")
        assert apply(client, path, second)["status"] == "awaiting_verification"
        close = action("verify", 6, effective=True, note="重新抽验十件均合格")
        assert client.post(write, json=close).status_code == 422
        assert client.post(write, json=close | {"disposition": "other"}).status_code == 422
        close["disposition"] = "release_after_rework"
        closed = apply(client, path, close)
        assert closed["disposition"] == close["disposition"]
        assert (closed["ncr_no"], closed["status"], closed["version"]) == (ncr, "closed", 7)
        assert [event["version"] for event in closed["history"]] == list(range(1, 8))
        assert apply(client, path, inspect) == closed
        events = {event["version"]: event for event in closed["history"]}
        assert events[3]["details"]["note"] == contain["note"]
        assert events[4]["details"]["root_cause"] == first["root_cause"]
        assert events[5]["details"]["effective"] is False
        assert events[7]["details"]["note"] == close["note"]
        assert events[7]["details"]["disposition"] == close["disposition"]
        assert all(event["actor_name"] and event["at"] for event in events.values())
        assert client.post(write, json=action("contain", 7, note="篡改已结案")).status_code == 409
        assert client.get(path).json() == closed


def test_permissions_revocation_and_cross_tenant_scope(host, mod_accounts):
    open_host, set_permissions = host
    body = plan()
    with open_host() as client:
        case = record(client, body)
        path = f"{INSPECTIONS}/{case['id']}"
        inspect = action("inspect", 1, defective_qty=0, note="抽样均合格")
        set_permissions("qms.view")
        assert client.get(INSPECTIONS).json()["can_edit"] is False
        assert client.get(path).status_code == 200
        assert client.post(path + "/actions", json=inspect).status_code == 403
        set_permissions("qms.edit")
        assert client.get(path).status_code == 403
        assert client.post(INSPECTIONS, json=plan()).status_code == 403
        set_permissions("qms.view", "qms.edit")
        grant(mod_accounts, 1, [])
        assert client.get(path).status_code == 403
        assert client.post(path + "/actions", json=inspect).status_code == 403
        grant(mod_accounts, 1, [MOD_ID])
        assert client.get(path).json() == case
        client.cookies.clear()
        assert client.get(path).status_code in (401, 403)
    with open_host(tenant=2) as other:
        assert other.get(INSPECTIONS).json()["total"] == 0
        assert other.get(path).status_code == 404
        assert other.post(path + "/actions", json=inspect).status_code == 404
        second = record(other, body | {"product": "二公司物料"})
        assert second["product"] == "二公司物料"
    with open_host() as first:
        assert first.get(path).json() == case


def test_concurrent_create_reuse_and_request_identity_across_inspections(host):
    open_host, _ = host
    draft = plan()
    with open_host() as client:
        with ThreadPoolExecutor(max_workers=2) as workers:
            copies = list(workers.map(lambda body: record(client, body), (draft, draft)))
        assert copies[0] == copies[1]
        assert client.get(INSPECTIONS).json()["total"] == 1
        first = f"{INSPECTIONS}/{copies[0]['id']}"
        second_case = record(client, plan(batch_no="RM-032"))
        second = f"{INSPECTIONS}/{second_case['id']}"
        inspection = action("inspect", 1, defective_qty=0, note="全数合格")
        apply(client, first, inspection)
        assert client.post(second + "/actions", json=inspection).status_code == 409
        assert client.get(second).json() == second_case


def test_concurrent_actions_have_one_winner_and_one_history_entry(host):
    open_host, _ = host
    with open_host() as client:
        case = record(client, plan(stage="final"))
        path = f"{INSPECTIONS}/{case['id']}"
        actions = [
            action("inspect", 1, defective_qty=count, note=f"复核记录 {count}") for count in (0, 2)
        ]
        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts = list(
                workers.map(lambda body: client.post(path + "/actions", json=body), actions)
            )
        assert sorted(result.status_code for result in attempts) == [200, 409]
        committed = next(result.json() for result in attempts if result.status_code == 200)
        assert client.get(path).json() == committed
        assert len(committed["history"]) == committed["version"] == 2


def test_invalid_counts_and_stage_are_rejected_without_mutation(host):
    open_host, _ = host
    with open_host() as client:
        for changes in (
            {"stage": "unrecognized"},
            {"lot_size": 0},
            {"sample_size": 0},
            {"sample_size": 101},
            {"accept_limit": -1},
            {"accept_limit": 11},
            {"lot_size": 1_000_000_001},
            {"tenant_id": 2},
            {"standard": " "},
        ):
            response = client.post(INSPECTIONS, json=plan(**changes))
            assert response.status_code == 422, (changes, response.text)
        assert client.get(INSPECTIONS).json()["total"] == 0
        case = record(client, plan())
        path = f"{INSPECTIONS}/{case['id']}"
        for count in (-1, 11):
            bad = action("inspect", 1, defective_qty=count, note="数量越界")
            assert client.post(path + "/actions", json=bad).status_code == 422
        assert client.get(path).json() == case
