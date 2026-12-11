"""Exercise installed service Mod entry points against owner-scoped SQLite storage."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from app.mod_sdk.industry_seed import industry_mod_id_for, open_industry_seed_mod_ids
from tests.fixtures.industry_entry import installed_entry

PACKS = [
    ("餐饮", "restaurant-dining-industry"),
    ("酒店", "hotel-accommodation-industry"),
    ("旅游文体", "tourism-sports-venue-industry"),
    ("生活服务", "resident-repair-industry"),
    ("美容健康", "beauty-wellness-industry"),
    ("家政", "housekeeping-community-industry"),
]
MODS = Path(__file__).resolve().parents[1] / "mods" / "industry"


@pytest.fixture
def mount_service(tmp_path, monkeypatch):
    scope = SimpleNamespace(owner="tenant:1", authorized=True, active_mod=None)
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)
    monkeypatch.setattr(construction_business, "get_logged_in_user", lambda request: object())
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope",
        lambda user: (scope.owner, scope.authorized),
    )

    def mount(mod_id):
        entry = installed_entry(MODS / mod_id, mod_id)
        app = FastAPI()
        scope.active_mod = mod_id

        @app.middleware("http")
        async def apply_test_context(request, call_next):
            request.state.mod_context = ModContext(mod_id=scope.active_mod, verified=True)
            return await call_next(request)

        entry.register_fastapi_routes(app, mod_id)
        return TestClient(app), f"/api/mod/{mod_id}/workspace", scope

    return mount


def record(code, **data):
    return {"code": code, "title": code, "data": data}


def booking(code, start="2030-05-06T08:00:00+08:00", end="2030-05-06T10:00:00+08:00"):
    return record(code, resource="R1", customer="C1", service="服务内容", start=start, end=end)


@pytest.mark.parametrize(("industry", "mod_id"), PACKS)
def test_resource_booking_and_confirmed_delivery(mount_service, industry, mod_id):
    client, api, scope = mount_service(mod_id)
    path = MODS / mod_id / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert not validate_industry_manifest(path)
    assert industry_mod_id_for(industry) == mod_id
    assert mod_id in open_industry_seed_mod_ids()
    assert client.get(api).json()["sections"] == manifest["service_business"]["sections"]
    resources, bookings, deliveries = [api + "/" + name for name in ("resources", "bookings", "deliveries")]

    assert client.post(bookings, json=booking("B1")).status_code == 422
    resource = record("R1", location="门店 A", specialty="服务范围")
    assert client.post(resources, json=resource).status_code == 201
    first = client.post(bookings, json=booking("B1")).json()
    assert first["stage"] == 0
    assert client.post(bookings, json=booking("B1")).json() == first
    assert client.post(bookings, json=booking("B2")).status_code == 409
    assert client.patch(resources + "/R1/advance", json={"revision": 1}).status_code == 409

    in_service = client.patch(bookings + "/B1/advance", json={"revision": 1}).json()
    assert in_service["stage"] == 1
    assert client.patch(bookings + "/B1/advance", json={"revision": 1}).status_code == 409
    assert client.patch(bookings + "/B1/advance", json={"revision": 2}).status_code == 409
    proof = record("P1", booking="B1", accepted_by="OP1", outcome="交付验收完成")
    assert client.post(deliveries, json=proof).status_code == 201
    assert client.patch(bookings + "/B1/advance", json={"revision": 2}).status_code == 409
    assert client.patch(deliveries + "/P1/advance", json={"revision": 1}).json()["stage"] == 1
    closed = client.patch(bookings + "/B1/advance", json={"revision": 2}).json()
    assert closed["stage"] == 2 and closed["revision"] == 3
    assert client.get(bookings).json()["records"] == [closed]
    assert client.get(deliveries).json()["records"][0]["data"] == proof["data"]
    params = {"ref_field": "booking", "ref_code": "B1"}
    assert [r["code"] for r in client.get(deliveries, params=params).json()["records"]] == ["P1"]
    assert client.get(deliveries, params={**params, "ref_code": "B10"}).json()["records"] == []
    assert client.get(deliveries, params={**params, "ref_field": "outcome"}).status_code == 422
    assert client.post(bookings, json=booking("B1")).json() == closed
    assert client.patch(resources + "/R1/advance", json={"revision": 1}).json()["stage"] == 1
    assert client.post(bookings, json=booking("B3")).status_code == 409

    scope.owner = "tenant:2"
    assert client.get(deliveries, params=params).json()["records"] == []
    assert client.get(bookings).json()["records"] == []
    assert client.post(deliveries, json=proof).status_code == 422
    scope.authorized = False
    assert client.get(api).status_code == 403
    scope.authorized = True
    scope.active_mod = "unknown"
    assert client.get(api).status_code == 403


def test_overlapping_hotel_requests_and_rebooking_after_cancel(mount_service):
    client, api, _ = mount_service("hotel-accommodation-industry")
    assert client.post(api + "/resources", json=record("R1", location="主楼", specialty="标准间")).status_code == 201
    bookings = api + "/bookings"

    def reserve(code):
        return client.post(bookings, json=booking(code))

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(reserve, ["A", "B"]))
    assert sorted(response.status_code for response in replies) == [201, 409]
    winner = next(reply.json()["code"] for reply in replies if reply.status_code == 201)
    assert client.post(bookings, json=booking("UTC", "2030-05-06T01:00:00Z", "2030-05-06T03:00:00Z")).status_code == 409
    cancel = bookings + "/" + winner + "/cancel"
    cancelled = client.patch(cancel, json={"revision": 1}).json()
    assert cancelled["stage"] == -1
    assert client.patch(cancel, json={"revision": 1}).json() == cancelled
    assert reserve("C").status_code == 201
    assert client.post(bookings, json=booking("D", "2030-05-06T02:00:00Z", "2030-05-06T03:00:00Z")).status_code == 201
    invalid = booking("E", "2030-05-06T06:00:00Z", "2030-05-06T05:00:00Z")
    assert client.post(bookings, json=invalid).status_code == 422
    assert {r["code"] for r in client.get(bookings).json()["records"]} == {winner, "C", "D"}



def test_existing_bookings_are_indexed_for_each_exclusive_resource(tmp_path):
    section = {
        "id": "appointments",
        "period": {"exclusive_resources": ["staff", "room"], "start": "begins", "end": "ends"},
    }
    first = {"staff": "S", "room": "R", "begins": "2027-01-01", "ends": "2027-01-02"}
    from contextlib import closing

    from fastapi import HTTPException

    with closing(construction_business.connect(tmp_path / "legacy.db")) as conn, conn:
        conn.execute(
            "INSERT INTO business_records(section,code,title,data) VALUES(?,?,?,?)",
            ("appointments", "original", "Existing booking", json.dumps(first)),
        )
        calls = []
        conn.set_trace_callback(calls.append)
        adjacent = {**first, "begins": "2027-01-02", "ends": "2027-01-03"}
        construction_business.check_reservation(conn, section, adjacent)
        probes = [sql for sql in calls if " ".join(sql.split()).startswith("SELECT 1 FROM business_records")]
        conn.set_trace_callback(None)
        assert len(probes) == 2
        for sql in probes:
            plan = conn.execute("EXPLAIN QUERY PLAN " + sql).fetchone()[3]
            assert "USING INDEX reservation_" in plan and "<expr>>?" in plan
        for changes in [{"staff": "other"}, {"room": "other"}]:
            with pytest.raises(HTTPException) as exc:
                construction_business.check_reservation(conn, section, {**first, **changes})
            assert exc.value.status_code == 409
        conn.execute("UPDATE business_records SET stage=-1")
        construction_business.check_reservation(conn, section, first)

def test_hotel_booking_receipts_filter_before_pagination(mount_service):
    client, api, scope = mount_service("hotel-accommodation-industry")
    for resource in ("R1", "R10"):
        assert client.post(api + "/resources",
                           json=record(resource, location="A", specialty="标准间")).status_code == 201
    # Use non-overlapping dated bookings on the same room, interleaved with a similar room code.
    for day in range(101):
        start = date(2030, 1, 1) + timedelta(days=day)
        for resource in ("R1", "R10"):
            body = booking(f"B{day:03d}-{resource}", f"{start}T08:00:00Z", f"{start}T09:00:00Z")
            body["data"]["resource"] = resource
            assert client.post(api + "/bookings", json=body).status_code == 201
    params = {"ref_field": "resource", "ref_code": "R1"}
    first = client.get(api + "/bookings", params=params).json()
    assert [r["code"] for r in first["records"]] == [f"B{n:03d}-R1" for n in range(100)]
    assert first["next_after"] == "B099-R1"
    second = client.get(api + "/bookings", params={**params, "after": first["next_after"]}).json()
    assert [r["code"] for r in second["records"]] == ["B100-R1"]
    assert second["next_after"] is None
    scope.owner = "tenant:2"
    assert client.get(api + "/bookings", params=params).json() == {"records": [], "next_after": None}


def test_restaurant_kitchen_orders_gate_table_turnover(mount_service):
    client, api, scope = mount_service("restaurant-dining-industry")
    resources, bookings, kitchen, deliveries = [
        api + "/" + name for name in ("resources", "bookings", "kitchen_orders", "deliveries")
    ]
    assert client.post(resources, json=record("R1", location="门店 A", specialty="堂食")).status_code == 201
    assert client.post(bookings, json=booking("B1")).status_code == 201
    assert client.patch(bookings + "/B1/advance", json={"revision": 1}).status_code == 200

    order = record("K1", booking="B1", menu_item="DISH-1", quantity="2", preparation="少盐")
    assert client.post(kitchen, json={**order, "data": {**order["data"], "booking": "missing"}}).status_code == 422
    for invalid in ("0", "-1", "1.5"):
        assert client.post(kitchen, json={**order, "data": {**order["data"], "quantity": invalid}}).status_code == 422
    created = client.post(kitchen, json=order)
    assert created.status_code == 201 and created.json()["stage"] == 0
    assert client.post(kitchen, json=order).json() == created.json()
    assert client.post(kitchen, json={**order, "data": {**order["data"], "quantity": "3"}}).status_code == 409
    second = record("K2", booking="B1", menu_item="DISH-2", quantity="1", preparation="无")
    assert client.post(kitchen, json=second).status_code == 201
    voided = client.patch(kitchen + "/K2/cancel", json={"revision": 1})
    assert voided.status_code == 200 and voided.json()["stage"] == -1
    assert client.patch(kitchen + "/K2/cancel", json={"revision": 1}).json() == voided.json()

    proof = record("P1", booking="B1", accepted_by="OP1", outcome="清台复核")
    assert client.post(deliveries, json=proof).status_code == 201
    assert client.patch(deliveries + "/P1/advance", json={"revision": 1}).status_code == 200
    assert client.patch(bookings + "/B1/advance", json={"revision": 2}).status_code == 409
    assert client.patch(kitchen + "/K1/advance", json={"revision": 1}).json()["stage"] == 1
    assert client.patch(kitchen + "/K1/cancel", json={"revision": 2}).status_code == 409
    assert client.patch(bookings + "/B1/advance", json={"revision": 2}).status_code == 409
    assert client.patch(kitchen + "/K1/advance", json={"revision": 2}).json()["stage"] == 2
    assert client.patch(bookings + "/B1/advance", json={"revision": 2}).json()["stage"] == 2
    assert client.post(kitchen, json={**order, "code": "K3"}).status_code == 409

    # Re-register the actual package against the same owner workspace and read the persisted receipts.
    client, api, scope = mount_service("restaurant-dining-industry")
    kitchen = api + "/kitchen_orders"
    params = {"ref_field": "booking", "ref_code": "B1"}
    rows = client.get(kitchen, params=params).json()["records"]
    assert [(row["code"], row["stage"]) for row in rows] == [("K1", 2), ("K2", -1)]
    assert rows[0]["data"] == order["data"]
    assert client.get(kitchen, params={**params, "ref_code": "B10"}).json()["records"] == []
    scope.owner = "tenant:2"
    assert client.get(kitchen, params=params).json()["records"] == []
    assert client.post(kitchen, json=order).status_code == 422
    scope.authorized = False
    assert client.get(kitchen).status_code == 403


@pytest.mark.parametrize("mod_id", [
    "hotel-accommodation-industry", "tourism-sports-venue-industry", "beauty-wellness-industry",
    "housekeeping-community-industry",
])
def test_hotel_checkout_correction(mount_service, mod_id):
    client, api, scope = mount_service(mod_id)
    rooms, bookings, deliveries = (api + "/" + name for name in ("resources", "bookings", "deliveries"))
    assert client.post(rooms, json=record("R1", location="A-101", specialty="标准间")).status_code == 201
    assert client.post(bookings, json=booking("B1")).status_code == 201
    proof = record("P1", booking="B1", accepted_by="OP1", outcome="误录")
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(
            lambda code: client.post(deliveries, json={**proof, "code": code}),
            ["P1", "P2"],
        ))
    assert sorted(response.status_code for response in replies) == [201, 409]
    winner = next(response.json()["code"] for response in replies if response.status_code == 201)
    original = next(response.json() for response in replies if response.status_code == 201)
    assert client.post(deliveries, json={**proof, "code": winner}).json() == original

    def transition(url, code, revision, action="advance"):
        return client.patch(f"{url}/{code}/{action}", json={"revision": revision})

    assert transition(deliveries, winner, 1).status_code == 409
    assert transition(deliveries, winner, 2, "cancel").status_code == 409
    cancelled = transition(deliveries, winner, 1, "cancel")
    assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
    assert transition(deliveries, winner, 1, "cancel").json() == cancelled.json()
    assert transition(deliveries, winner, 2).status_code == 409
    assert transition(bookings, "B1", 1).status_code == 200
    assert transition(bookings, "B1", 2).status_code == 409
    corrected = record("FINAL", booking="B1", accepted_by="OP2", outcome="查房完成")
    assert client.post(deliveries, json=corrected).status_code == 201
    assert client.post(deliveries, json={**corrected, "code": "DUP"}).status_code == 409
    assert transition(bookings, "B1", 2).status_code == 409
    assert transition(deliveries, "FINAL", 1).status_code == 200
    assert transition(deliveries, "FINAL", 2, "cancel").status_code == 409
    assert transition(bookings, "B1", 2).json()["stage"] == 2
    assert client.post(deliveries, json={**corrected, "code": "LATE"}).status_code == 409

    reopened, _, _ = mount_service(mod_id)
    rows = reopened.get(deliveries).json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {winner: -1, "FINAL": 1}
    assert next(row for row in rows if row["code"] == winner)["data"] == proof["data"]
    scope.owner = "tenant:2"
    assert reopened.get(deliveries).json()["records"] == []
    scope.authorized = False
    assert reopened.get(api).status_code == 403

@pytest.mark.parametrize("mod_id", [
    "tourism-sports-venue-industry", "beauty-wellness-industry", "housekeeping-community-industry",
])
def test_venue_pending_handover_correction_releases_cancelled_booking(mount_service, mod_id):
    client, api, _ = mount_service(mod_id)
    resources, bookings, deliveries = (
        api + "/" + name for name in ("resources", "bookings", "deliveries")
    )
    assert client.post(resources, json=record("R1", location="球馆A", specialty="包场")).status_code == 201
    assert client.post(bookings, json=booking("B1")).status_code == 201
    proof = record("P1", booking="B1", accepted_by="OP1", outcome="误录交还")
    assert client.post(deliveries, json=proof).status_code == 201
    assert client.patch(deliveries + "/P1/advance", json={"revision": 1}).status_code == 409
    assert client.patch(bookings + "/B1/cancel", json={"revision": 1}).status_code == 409
    cancelled = client.patch(deliveries + "/P1/cancel", json={"revision": 1})
    assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
    assert client.patch(bookings + "/B1/cancel", json={"revision": 1}).json()["stage"] == -1
    assert client.post(deliveries, json={**proof, "code": "LATE"}).status_code == 409
    assert client.post(bookings, json=booking("B2")).status_code == 201
    assert client.get(deliveries).json()["records"][0]["stage"] == -1

def test_restaurant_actual_seating_is_exclusive_until_turnover(mount_service):
    client, api, scope = mount_service("restaurant-dining-industry")
    resources, bookings, deliveries = [api + "/" + name for name in ("resources", "bookings", "deliveries")]
    for table in ("R1", "R10"):
        assert client.post(resources, json=record(table, location="A", specialty="堂食")).status_code == 201
    for code, start, end in (
        ("A", "2030-05-06T08:00:00Z", "2030-05-06T09:00:00Z"),
        ("B", "2030-05-06T09:00:00Z", "2030-05-06T10:00:00Z"),
    ):
        assert client.post(bookings, json=booking(code, start, end)).status_code == 201
    independent = booking("C")
    independent["data"]["resource"] = "R10"
    assert client.post(bookings, json=independent).status_code == 201

    def seat(code):
        return client.patch(f"{bookings}/{code}/advance", json={"revision": 1})

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(seat, ("A", "B")))
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner = next(r.json()["code"] for r in replies if r.status_code == 200)
    loser = "B" if winner == "A" else "A"
    assert seat("C").status_code == 200
    rows = {r["code"]: r for r in client.get(bookings).json()["records"]}
    assert (rows[loser]["stage"], rows[loser]["revision"]) == (0, 1)
    assert rows[winner]["stage"] == 1
    assert seat(loser).status_code == 409

    proof = record("TURN", booking=winner, accepted_by="OP1", outcome="清台完成")
    assert client.post(deliveries, json=proof).status_code == 201
    assert client.patch(deliveries + "/TURN/advance", json={"revision": 1}).status_code == 200
    assert client.patch(f"{bookings}/{winner}/advance", json={"revision": 2}).status_code == 200
    assert seat(loser).status_code == 200

    reopened, _, scope = mount_service("restaurant-dining-industry")
    assert {r["code"]: r["stage"] for r in reopened.get(bookings).json()["records"]} == {
        winner: 2, loser: 1, "C": 1,
    }
    scope.owner = "tenant:2"
    assert reopened.post(resources, json=record("R1", location="B", specialty="堂食")).status_code == 201
    assert reopened.post(bookings, json=booking("A")).status_code == 201
    assert reopened.patch(bookings + "/A/advance", json={"revision": 1}).status_code == 200
    scope.authorized = False
    assert reopened.patch(bookings + "/A/advance", json={"revision": 2}).status_code == 403
