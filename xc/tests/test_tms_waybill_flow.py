"""Replay, write contention and evidence invariants of the installed TMS API."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.mod_sdk.mods_bus import import_mod_backend_py

MOD = "xcagi-tms"
ROOT = Path(__file__).resolve().parents[1] / "mods" / "system" / MOD
BASE = f"/api/mod/{MOD}/waybills"
ORDER = {"waybill_no": "WD-008", "cargo": "冷藏件", "origin": "成都", "destination": "上海"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Actual install, sessions, entitlements and RBAC are exercised by the installation test.
    entry = import_mod_backend_py(str(ROOT), MOD, "blueprints")
    monkeypatch.setattr(
        entry,
        "_access",
        lambda *a, **k: (
            tmp_path / "db",
            (8, "调度员"),
            {"shipment.view", "shipment.create", "shipment.edit"},
        ),
    )
    app = FastAPI()
    entry.register_fastapi_routes(app, MOD)
    with TestClient(app) as http:
        yield http


def test_replay_and_state_transitions(client):
    made = client.post(BASE, json=ORDER)
    assert made.status_code == 201, made.text
    bill = made.json()
    path = f"{BASE}/{bill['id']}"
    assert (bill["status"], bill["version"]) == ("planned", 1)
    assert client.post(BASE, json={**ORDER, "cargo": "不同业务"}).status_code == 409

    def act(kind, version, **fields):
        return client.post(
            path + "/actions", json={"action": kind, "expected_version": version, **fields}
        )

    dispatch = {"carrier": "顺通", "vehicle": "川A009"}
    assert act("depart", 1).status_code == 409
    assert act("dispatch", 1, carrier="顺通", vehicle=" ").status_code == 422
    assert act("dispatch", 1, **dispatch).json()["status"] == "dispatched"
    assert act("depart", 2).json()["status"] == "in_transit"
    assert act("cancel", 3, note="已发车").status_code == 409
    assert act("exception", 3, note="道路封闭").json()["status"] == "exception"
    pod = {"recipient": "王女士", "proof_ref": "POD-203"}
    assert act("sign", 4, **pod).status_code == 409
    assert act("resolve", 4, note="绕行获准").json()["version"] == 5
    assert act("sign", 5, recipient="王女士").status_code == 422
    assert act("sign", 5, **pod, carrier="篡改").status_code == 422
    signed = act("sign", 5, **pod).json()
    assert signed["status"] == "signed" and signed["proof_ref"] == "POD-203"
    assert signed["carrier"] == "顺通" and signed["recipient"] == "王女士"
    assert act("dispatch", 1, **dispatch).json() == signed
    assert act("sign", 5, **pod).json() == signed
    assert act("sign", 5, **{**pod, "proof_ref": "POD-204"}).status_code == 409
    assert act("exception", 6, note="重复提交").status_code == 409
    assert client.post(BASE, json=ORDER).json() == signed
    assert client.get(path).json() == signed
    assert [e["version"] for e in signed["history"]] == list(range(1, 7))
    assert all(e["at"] and e["actor_id"] == 8 for e in signed["history"])


def test_literal_search_status_filter_and_pagination(client):
    client.post(BASE, json={**ORDER, "source_ref": "SALE-112"})
    client.post(BASE, json={**ORDER, "waybill_no": "WD-009"})

    def listing(**params):
        result = client.get(BASE, params=params)
        assert result.status_code == 200, result.text
        return result.json()

    assert listing(q="sale-112", status="planned")["total"] == 1
    assert listing(q="sale%", status="planned")["total"] == 0
    assert listing(status="signed")["data"] == []
    assert listing(page=2, per_page=1)["data"][0]["waybill_no"] == "WD-008"
    assert listing(page=3, per_page=1)["data"] == []
    assert client.get(BASE + f"/{2**65}").status_code == 422


def test_racing_dispatches_have_only_one_carrier(client):
    barrier = Barrier(2)

    def together(operation, choices):
        def send(choice):
            barrier.wait(timeout=10)
            return operation(choice)

        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(send, choices))

    creations = together(lambda body: client.post(BASE, json=body), [ORDER, ORDER])
    assert [r.status_code for r in creations] == [201, 201]
    assert creations[0].json()["id"] == creations[1].json()["id"]
    path = f"{BASE}/{creations[0].json()['id']}"

    def assign(carrier):
        return client.post(
            path + "/actions",
            json={
                "action": "dispatch",
                "expected_version": 1,
                "carrier": carrier,
                "vehicle": "川A-1",
            },
        )

    outcomes = together(assign, ["甲", "乙"])
    assert sorted(r.status_code for r in outcomes) == [200, 409]
    measured = client.get(path).json()
    assert measured["version"] == len(measured["history"]) == 2
    assert measured["carrier"] == next(
        r.json()["carrier"] for r in outcomes if r.status_code == 200
    )


@pytest.mark.parametrize("dispatch_first", [False, True], ids=["before_dispatch", "after_dispatch"])
def test_cancel_before_departure_records_reason_once(client, dispatch_first):
    bill = client.post(BASE, json=ORDER).json()
    path = f"{BASE}/{bill['id']}/actions"
    if dispatch_first:
        bill = client.post(
            path,
            json={
                "expected_version": 1,
                "action": "dispatch",
                "carrier": "顺通",
                "vehicle": "川A009",
            },
        ).json()
    action = {"expected_version": bill["version"], "action": "cancel"}
    assert client.post(path, json=action).status_code == 422
    action["note"] = "发货方撤回委托"
    cancelled = client.post(path, json=action).json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["history"][-1]["note"] == action["note"]
    assert cancelled["version"] == bill["version"] + 1
    assert client.post(path, json=action).json() == cancelled
    assert client.post(path, json={**action, "note": "已更改原因"}).status_code == 409
    assert (
        client.post(
            path,
            json={
                "action": "depart",
                "expected_version": cancelled["version"],
            },
        ).status_code
        == 409
    )
    assert client.get(BASE, params={"status": "cancelled"}).json()["total"] == 1
