"""Each public company choice resolves to an explicit enterprise business entry."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.mod_sdk.industry_baseline import build_onboarding_industry_catalog
from app.mod_sdk.industry_seed import industry_mod_id_for
from tests.fixtures.industry_entry import installed_entry
from tests.test_business_services_industries import open_workspace as open_workspace
from tests.test_business_services_industries import payload
from app.mod_sdk.mod_source_paths import mod_source_dir

ROOT = Path(__file__).resolve().parents[1]


def test_all_company_choices_reach_their_business_package():
    document = json.loads((ROOT / "config/industry_presets.json").read_text(encoding="utf-8"))
    baseline = json.loads((ROOT / "config/industry_baseline.json").read_text(encoding="utf-8"))
    options = document["company_industry_catalog"]["options"]
    options_by_id = {row["id"]: row for row in options}
    assert len(options) == len(options_by_id) == 63
    assert set(options_by_id) == set(baseline["onboarding_open_industry_ids"])
    assert set(options_by_id) <= set(document["presets"])
    catalog = build_onboarding_industry_catalog()
    ids = set()
    for row in catalog["open_packages"]:
        iid = row["industry_id"]
        mid = industry_mod_id_for(iid)
        assert row["selectable"] and row["mod_id"] == mid and mid not in ids
        ids.add(mid)
        if iid == "通用":
            assert mid == "xcagi-planner-bridge"
            assert "xcagi-erp-domain-bridge" in baseline["industries"][iid]["host_mod_ids"]
            continue
        directory = mod_source_dir(mid, repo_root=ROOT)
        assert directory == ROOT / "mods" / "industry" / mid
        assert validate_industry_manifest(directory / "manifest.json") == []
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["industry"]["id"] == iid
        assert callable(installed_entry(directory, mid).register_fastapi_routes)
        assert (directory / (manifest["frontend"]["routes"] + ".js")).is_file()
        assert any(entry["path"].startswith(f"/mod/{mid}/") for entry in manifest["frontend"]["menu"])
    assert len(ids) == 63

def test_event_convention_acceptance_correction(open_workspace):
    client, base, user = open_workspace("会展")
    venue, event, work, acceptance = client.get(base).json()["sections"]
    for section in (venue, event, work):
        assert client.post(f"{base}/{section['id']}", json=payload(section)).status_code == 201
    work_url = f"{base}/work_orders"
    receipt_url = f"{base}/acceptance"
    event_url = f"{base}/events"

    def transition(url, code, revision, action="advance"):
        return client.patch(f"{url}/{code}/{action}", json={"revision": revision})

    evidence = payload(acceptance)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda code: client.post(receipt_url, json={**evidence, "code": code}),
            ["A", "B"],
        ))
    assert sorted(result.status_code for result in results) == [201, 409]
    winner = next(result.json()["code"] for result in results if result.status_code == 201)
    assert client.post(receipt_url, json={**evidence, "code": winner}).status_code == 201
    assert transition(receipt_url, winner, 1).status_code == 409
    assert transition(receipt_url, winner, 2, "cancel").status_code == 409
    cancelled = transition(receipt_url, winner, 1, "cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["stage"] == -1
    assert transition(receipt_url, winner, 1, "cancel").json() == cancelled.json()
    assert transition(receipt_url, winner, 2).status_code == 409
    assert client.post(receipt_url, json={**evidence, "code": "REBUILT"}).status_code == 201
    assert transition(work_url, work["id"], 1).status_code == 200
    assert transition(event_url, event["id"], 1).status_code == 200
    assert transition(work_url, work["id"], 2).status_code == 409
    assert transition(event_url, event["id"], 2).status_code == 409
    assert transition(receipt_url, "REBUILT", 1).status_code == 200
    assert transition(receipt_url, "REBUILT", 2, "cancel").status_code == 409
    assert transition(work_url, work["id"], 2).status_code == 200
    assert transition(event_url, event["id"], 2).status_code == 200

    reopened, _, _ = open_workspace("会展")
    rows = reopened.get(receipt_url).json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {winner: -1, "REBUILT": 1}
    user.tenant_id = 2
    assert reopened.get(receipt_url).json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403

def test_resident_repair_acceptance_correction(open_workspace):
    client, base, user = open_workspace("生活服务")
    resource, dispatch, acceptance = client.get(base).json()["sections"]
    for section in (resource, dispatch):
        assert client.post(f"{base}/{section['id']}", json=payload(section)).status_code == 201
    orders, receipts = f"{base}/bookings", f"{base}/deliveries"
    evidence = payload(acceptance)

    def transition(url, code, revision, action="advance"):
        return client.patch(f"{url}/{code}/{action}", json={"revision": revision})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda code: client.post(receipts, json={**evidence, "code": code}), ["A", "B"]
        ))
    assert sorted(result.status_code for result in results) == [201, 409]
    original = next(result.json() for result in results if result.status_code == 201)
    winner = original["code"]
    assert client.post(receipts, json={**evidence, "code": winner}).json() == original
    assert transition(receipts, winner, 1).status_code == 409
    assert transition(receipts, winner, 2, "cancel").status_code == 409
    cancelled = transition(receipts, winner, 1, "cancel")
    assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
    assert transition(receipts, winner, 1, "cancel").json() == cancelled.json()
    assert transition(receipts, winner, 2).status_code == 409
    assert transition(orders, dispatch["id"], 1).status_code == 200
    assert transition(orders, dispatch["id"], 2).status_code == 409
    corrected = {**evidence, "code": "FINAL", "data": {**evidence["data"], "outcome": "维修完成"}}
    assert client.post(receipts, json=corrected).status_code == 201
    assert client.post(receipts, json={**corrected, "code": "DUP"}).status_code == 409
    assert transition(orders, dispatch["id"], 2).status_code == 409
    assert transition(receipts, "FINAL", 1).status_code == 200
    assert transition(receipts, "FINAL", 2, "cancel").status_code == 409
    assert transition(orders, dispatch["id"], 2).json()["stage"] == 2
    assert client.post(receipts, json={**corrected, "code": "LATE"}).status_code == 409

    reopened, _, _ = open_workspace("生活服务")
    rows = reopened.get(receipts, params={"ref_field": "booking", "ref_code": dispatch["id"]}).json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {winner: -1, "FINAL": 1}
    assert next(row for row in rows if row["code"] == winner)["data"] == evidence["data"]
    user.tenant_id = 2
    assert reopened.get(receipts).json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403


def test_resident_repair_corrected_dispatch_can_release_slot(open_workspace):
    client, base, _ = open_workspace("生活服务")
    resource, dispatch, acceptance = client.get(base).json()["sections"]
    for section in (resource, dispatch, acceptance):
        assert client.post(f"{base}/{section['id']}", json=payload(section)).status_code == 201
    order = f"{base}/bookings/{dispatch['id']}/cancel"
    receipt = f"{base}/deliveries/{acceptance['id']}/cancel"
    assert client.patch(order, json={"revision": 1}).status_code == 409
    assert client.patch(receipt, json={"revision": 1}).status_code == 200
    assert client.patch(order, json={"revision": 1}).json()["stage"] == -1
    assert client.post(f"{base}/bookings", json={**payload(dispatch), "code": "REBOOK"}).status_code == 201

def test_healthcare_attendance_correction_and_archive(open_workspace):
    client, base, user = open_workspace("医疗健康")
    master, appointment, attendance = client.get(base).json()["sections"]
    assert client.post(f"{base}/intake", json=payload(master)).status_code == 201
    booking = payload(appointment)
    assert client.post(f"{base}/appointments", json=booking).status_code == 201
    receipt = {
        **payload(attendance),
        "code": "BAD",
        "data": {
            "appointment": "appointments",
            "outcome": "未到场",
            "evidence_ref": "TEST-ERR",
            "recorded": "2027-01-10",
        },
    }

    def transition(section, code, revision, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    receipts = f"{base}/attendance"
    assert client.post(receipts, json=receipt).status_code == 201
    assert transition("attendance", "BAD", 1).status_code == 409
    assert client.post(receipts, json={**receipt, "code": "DUP"}).status_code == 409
    assert transition("appointments", "appointments", 1, "cancel").status_code == 409
    assert transition("attendance", "BAD", 2, "cancel").status_code == 409
    cancelled = transition("attendance", "BAD", 1, "cancel")
    assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
    assert transition("attendance", "BAD", 1, "cancel").json() == cancelled.json()
    assert transition("attendance", "BAD", 2).status_code == 409
    assert transition("appointments", "appointments", 1).status_code == 200
    assert transition("appointments", "appointments", 2).status_code == 409
    corrected = {
        **receipt,
        "code": "GOOD",
        "data": {**receipt["data"], "outcome": "已到场", "evidence_ref": "TEST-OK"},
    }
    assert client.post(receipts, json=corrected).status_code == 201
    assert transition("appointments", "appointments", 2).status_code == 409
    assert transition("attendance", "GOOD", 1).status_code == 200
    assert transition("attendance", "GOOD", 2, "cancel").status_code == 409
    assert transition("appointments", "appointments", 2).json()["stage"] == 2
    assert client.post(receipts, json={**corrected, "code": "LATE"}).status_code == 409
    reopened, _, _ = open_workspace("医疗健康")
    rows = reopened.get(receipts, params={"ref_field": "appointment", "ref_code": "appointments"}).json()["records"]
    assert [(row["code"], row["stage"]) for row in rows] == [("BAD", -1), ("GOOD", 1)]
    assert rows[0]["data"] == receipt["data"]
    user.tenant_id = 2
    assert reopened.get(receipts).json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403


def test_healthcare_erroneous_attendance_can_release_booking_slot(open_workspace):
    client, base, _ = open_workspace("医疗健康")
    master, appointment, attendance = client.get(base).json()["sections"]
    assert client.post(f"{base}/intake", json=payload(master)).status_code == 201
    booking = payload(appointment)
    assert client.post(f"{base}/appointments", json=booking).status_code == 201
    receipt = payload(attendance)
    receipt["data"]["outcome"] = "未到场"
    assert client.post(f"{base}/attendance", json=receipt).status_code == 201
    cancel = f"{base}/appointments/appointments/cancel"
    assert client.patch(cancel, json={"revision": 1}).status_code == 409
    assert client.patch(f"{base}/attendance/attendance/cancel", json={"revision": 1}).status_code == 200
    assert client.patch(cancel, json={"revision": 1}).json()["stage"] == -1
    assert client.post(f"{base}/appointments", json={**booking, "code": "REBOOK"}).status_code == 201
