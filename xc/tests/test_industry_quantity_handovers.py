"""Exercise the installed package entry, tenant session, SQLite receipt and replay."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.industry_entry import installed_entry

from app.db.models.tenant import Tenant
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContextMiddleware
from app.mod_sdk.industry_seed import industry_mod_id_for
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

ROOT = Path(__file__).resolve().parents[1]
PROFILES = sorted(p.parent.name for p in (ROOT / "mods/industry").glob("*/manifest.json")
                  if "quantity_handover" in json.loads(p.read_text(encoding="utf-8")))
assert len(PROFILES) == 27


@pytest.fixture
def accounts(trusted_actor, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    # Supply installed-package availability. Enterprise identity and owner access use host SQL.
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.ensure_mod_api_ready", lambda *a, **kw: True)
    owner, other, employee = [trusted_actor(tenant_id=tid) for tid in (70, 71, 70)]
    with owner.factory.begin() as db:
        for actor in (owner, other):
            db.add(Tenant(id=actor.tenant_id, code=f"org-{actor.tenant_id}", owner_user_id=actor.user_id))
    return owner.headers, other.headers, employee.headers


def client_for(mid):
    base = ROOT / "mods/industry" / mid
    mf = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    app = FastAPI()
    app.add_middleware(ModContextMiddleware)
    blueprint = installed_entry(base, mid)
    blueprint.register_fastapi_routes(app, mid)
    return TestClient(app)


def dispatch(unit):
    return {"code": "LOT-42", "subject": "P42", "receiver": "R42", "source_ref": "O42",
            "expected": "10.015", "unit": unit}


def receipt(code, approved, rejected, revision, reason=""):
    return {"code": code, "evidence": "POD-" + code, "accepted": approved, "rejected": rejected,
            "reason": reason, "revision": revision}


@pytest.mark.parametrize("mid", PROFILES)
def test_registered_partial_and_final_receipt_survive_restart(accounts, mid):
    owner, other, employee = accounts
    mf_path = ROOT / "mods/industry" / mid / "manifest.json"
    mf = json.loads(mf_path.read_text(encoding="utf-8"))
    assert not validate_industry_manifest(mf_path)
    assert industry_mod_id_for(mf["industry"]["id"]) == mid
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    with client_for(mid) as client:
        settings = client.get(path, headers=owner).json()["workflow"]
        assert settings == mf["quantity_handover"]
        payload = dispatch(settings["units"][0])
        whole = mid in {"automotive-sales-service-industry", "coating-industry", "accessories-packaging-industry"}
        if whole:
            payload["expected"] = "10"
        expected_total = payload["expected"]
        partial_amount = "4" if whole else "4.015"
        final_accepted = "9" if whole else "9.015"
        assert client.post(path, headers=employee, json=payload).status_code == 403
        assert client.get(path).status_code in {401, 403}
        for _ in range(2):
            opened = client.post(path, headers=owner, json=payload)
            assert opened.status_code == 201, opened.text
            assert opened.json()["revision"] == 1
        assert client.post(path, headers=owner, json={**payload, "expected": "12"}).status_code == 409
        def reason(note=""):
            return "MD1|" + json.dumps(["P42", "2099-12-31", "Q", "A", "T", note]) if mid == "pharma-medical-industry" else note
        received = receipt("R1", partial_amount, "0", 1, reason())
        target = item + "/receipts"
        assert client.post(target, headers=other, json=received).status_code == 404
        assert client.post(target, headers=owner, json={**received, "tenant_id": 71}).status_code == 422
        for _ in range(2):
            partial = client.post(target, headers=owner, json=received).json()
            assert (partial["status"], partial["outstanding"], partial["revision"]) == ("partial", "6", 2)
        assert client.post(target, headers=owner, json={**received, "code": "duplicate-proof"}).status_code == 409
        assert client.post(target, headers=owner, json=receipt("R2", "7" if whole else "6.001", "0", 2, reason())).status_code == 409
        assert client.post(target, headers=owner, json=receipt("R2", "5", "1", 2)).status_code == 422
        final = receipt("R2", "5", "1", 2, reason("包装破损，单独复核"))
        assert client.post(target, headers=owner, json=final).json()["status"] == "closed_with_discrepancy"
    with client_for(mid) as new_client:
        detail = new_client.get(item, headers=owner).json()
        assert detail["expected"] == expected_total and detail["accepted"] == final_accepted
        assert detail["rejected"] == "1" and detail["outstanding"] == "0"
        assert [r["code"] for r in detail["receipts"]] == ["R1", "R2"]
        assert all(r["recorded_at"] for r in detail["receipts"])
        assert new_client.get(path, headers=other).json()["records"] == []
        assert detail["unresolved_receipts"] == 1
        assert all(r["resolution"] is None for r in detail["receipts"])
        correction = {"outcome": "replacement_received", "evidence": "SIGNED-REDELIVERY-19",
                      "note": "破损的一件已补交并签收"}
        endpoint = item + "/receipts/R2/resolution"
        assert new_client.post(endpoint, headers=employee, json=correction).status_code == 403
        assert new_client.post(endpoint, headers=other, json=correction).status_code == 404
        assert new_client.post(item + "/receipts/R1/resolution", headers=owner,
                               json=correction).status_code == 422
        assert new_client.post(endpoint, headers=owner,
                               json={**correction, "evidence": final["evidence"]}).status_code == 422
        for _ in range(2):
            resolved = new_client.post(endpoint, headers=owner, json=correction)
            assert resolved.status_code == 201, resolved.text
            assert resolved.json()["unresolved_receipts"] == 0
        assert new_client.post(endpoint, headers=owner,
                               json={**correction, "outcome": "return_confirmed"}).status_code == 409
    with client_for(mid) as reopened:
        after = reopened.get(item, headers=owner).json()
        assert (after["accepted"], after["rejected"], after["revision"]) == (final_accepted, "1", 3)
        assert after["receipts"][0] == detail["receipts"][0]
        record = after["receipts"][1]
        assert {**record, "resolution": None} == detail["receipts"][1]
        assert {key: record["resolution"][key] for key in correction} == correction
        assert record["resolution"]["recorded_at"]
        assert reopened.get(path, headers=owner).json()["records"][0]["unresolved_receipts"] == 0


def test_simultaneous_receipts_cannot_consume_same_remainder(accounts):
    owner, _, _ = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    with client_for(mid) as client:
        assert client.post(path, json=dispatch("件"), headers=owner).status_code == 201
        def post(key):
            response = client.post(path + "/LOT-42/receipts", headers=owner,
                                   json=receipt(key, "10.015", "0", 1))
            return response.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(post, ["A", "B"])) == [201, 409]
        detail = client.get(path + "/LOT-42", headers=owner).json()
        assert (detail["status"], detail["outstanding"], len(detail["receipts"])) == ("accepted", "0", 1)


def test_concurrent_discrepancies_require_distinct_evidence(accounts):
    owner, _, _ = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    with client_for(mid) as client:
        assert client.post(path, headers=owner, json=dispatch("件")).status_code == 201
        for i in (1, 2):
            response = client.post(item + "/receipts", headers=owner,
                                   json=receipt(str(i), "0", "1", i, "缺件"))
            assert response.status_code == 201, response.text
        resolution = {"outcome": "variance_agreed", "evidence": "ACK-1", "note": "已签差异单"}

        def post(code):
            return client.post(f"{item}/receipts/{code}/resolution", headers=owner,
                               json=resolution).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(post, ("1", "2"))) == [201, 409]
        detail = client.get(item, headers=owner).json()
        assert detail["unresolved_receipts"] == 1
        assert detail["outstanding"] == "8.015"
        assert sum(r["resolution"] is not None for r in detail["receipts"]) == 1


def test_racing_to_resolve_one_receipt_preserves_the_winning_evidence(accounts):
    owner, _, _ = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    with client_for(mid) as client:
        assert client.post(path, headers=owner, json=dispatch("件")).status_code == 201
        assert client.post(item + "/receipts", headers=owner,
                           json=receipt("R1", "0", "1", 1, "缺件")).status_code == 201
        url = item + "/receipts/R1/resolution"
        payloads = [{"outcome": "variance_agreed", "evidence": "ACK-1", "note": "已确认差异"},
                    {"outcome": "return_confirmed", "evidence": "RETURN-2", "note": "已确认退回"}]

        def post(body):
            return client.post(url, headers=owner, json=body).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(post, payloads))
            assert sorted(statuses) == [201, 409]
            winner = payloads[statuses.index(201)]
            assert list(pool.map(post, (winner, winner))) == [201, 201]
        detail = client.get(item, headers=owner).json()
        assert (detail["unresolved_receipts"], detail["rejected"], detail["revision"]) == (0, "1", 2)
        row, = detail["receipts"]
        assert {k: row["resolution"][k] for k in winner} == winner


def test_historical_discrepancy_can_be_resolved_after_upgrade(accounts, tmp_path):
    owner, other, _ = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    with client_for(mid) as client:
        assert client.post(path, headers=owner, json=dispatch("件")).status_code == 201
        assert client.post(item + "/receipts", headers=owner,
                           json=receipt("OLD", "0", "10.015", 1, "待核对")).status_code == 201
    db_path, = tmp_path.rglob("handovers.db")
    # The pre-upgrade store only had dispatch and receipt. Keep their original rows and schema.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("DROP TABLE discrepancy_resolution")
        original = conn.execute("SELECT * FROM receipt").fetchall()
    with client_for(mid) as restarted:
        detail = restarted.get(item, headers=owner).json()
        assert (detail["unresolved_receipts"], detail["rejected"], detail["revision"]) == (1, "10.015", 2)
        url = item + "/receipts/OLD/resolution"
        result = {"outcome": "variance_agreed", "evidence": "ACK-HISTORY", "note": "差异已确认"}
        assert restarted.post(url, headers=other, json=result).status_code == 404
        assert restarted.post(url, headers=owner, json=result).json()["unresolved_receipts"] == 0
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT * FROM receipt").fetchall() == original
        assert conn.execute("SELECT evidence FROM discrepancy_resolution").fetchall() == [("ACK-HISTORY",)]



def test_wholesale_source_and_receiver_filters_keep_scope_across_pages(accounts):
    owner, other, employee = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    with client_for(mid) as client:
        payload = dispatch("件")
        for i in range(53):
            row = {**payload, "code": f"A{i:03}"}
            assert client.post(path, headers=owner, json=row).status_code == 201
        for code, changes in (
            ("A005X", {"source_ref": "O420"}),
            ("A006X", {"receiver": "R420"}),
            ("Z", {"source_ref": "' OR 1=1 --"}),
        ):
            assert client.post(path, headers=owner, json={**payload, "code": code, **changes}).status_code == 201
        assert client.post(path + "/A000/receipts", headers=owner,
                           json=receipt("R1", "4", "1", 1, "缺件")).status_code == 201
        filters = {"source_ref": "O42", "receiver": "R42"}
        first = client.get(path, headers=owner, params=filters).json()
        assert len(first["records"]) == 50
        assert first["records"][0]["unresolved_receipts"] == 1
        second = client.get(path, headers=owner,
                            params={**filters, "after": first["next_after"]}).json()
        assert second["next_after"] is None
        assert [r["code"] for r in first["records"] + second["records"]] == [
            f"A{i:03}" for i in range(53)
        ]
        exact = client.get(path, headers=owner, params={"source_ref": "O420"}).json()
        assert [r["code"] for r in exact["records"]] == ["A005X"]
        injected = client.get(path, headers=owner, params={"source_ref": "' OR 1=1 --"}).json()
        assert [r["code"] for r in injected["records"]] == ["Z"]
        assert client.get(path, headers=other, params=filters).json()["records"] == []
        assert client.get(path, headers=employee, params=filters).status_code == 403
        assert client.get(path, headers=owner, params={"source_ref": "x" * 201}).status_code == 422


def test_medical_positive_receipt_requires_matching_batch_current_expiry_and_references(accounts):
    owner, other, employee = accounts
    path = "/api/mod/pharma-medical-industry/handovers"
    item = path + "/LOT-42"
    target = item + "/receipts"
    fields = ["P42", "2099-12-31", "Q", "A", "T", ""]
    with client_for("pharma-medical-industry") as client:
        assert client.post(path, headers=owner, json={**dispatch("盒"), "expected": "10"}).status_code == 201
        for invalid in ("", "MD1|{}", "MD1|[1]", *(
            "MD1|" + json.dumps([*fields[:i], value, *fields[i+1:]])
            for i, value in ((0, "wrong"), (1, "2000-01-01"), (1, "2099-02-30"),
                             (1, "20991231"), (2, ""), (3, ""), (4, ""), (4, 7))
        )):
            assert client.post(target, headers=owner, json=receipt("R", "1", "0", 1, invalid)).status_code == 422
        body = receipt("R", "1", "0", 1, "MD1|" + json.dumps(fields))
        assert client.post(target, headers=other, json=body).status_code == 404
        assert client.post(target, headers=employee, json=body).status_code == 403
        for _ in range(2):
            assert client.post(target, headers=owner, json=body).status_code == 201
        assert client.post(target, headers=owner, json=receipt("D", "0", "1", 2, "标签不符")).status_code == 201
    with client_for("pharma-medical-industry") as client:
        result = client.get(item, headers=owner).json()
        assert (result["accepted"], result["rejected"], result["outstanding"]) == ("1", "1", "8")
        assert result["receipts"][0]["reason"] == body["reason"]
        assert result["revision"] == 3


def test_vehicle_whole_quantities_preserve_partial_receipts_and_tenant_scope(accounts):
    owner, other, employee = accounts
    path = "/api/mod/automotive-sales-service-industry/handovers"
    item = path + "/LOT-42"
    with client_for("automotive-sales-service-industry") as client:
        payload = dispatch("辆")
        for amount in ("0.5", "10.015"):
            assert client.post(path, headers=owner, json={**payload, "expected": amount}).status_code == 422
        assert client.get(path, headers=owner).json()["records"] == []
        payload["expected"] = "2.000"
        assert client.post(path, headers=employee, json=payload).status_code == 403
        assert client.post(path, headers=owner, json=payload).status_code == 201
        target = item + "/receipts"
        for accepted, rejected in (("0.5", "0.5"), ("0.999", "0"), ("1", "0.001")):
            invalid = receipt("R1", accepted, rejected, 1, "待核对")
            assert client.post(target, headers=owner, json=invalid).status_code == 422
        assert client.get(item, headers=owner).json()["receipts"] == []
        first = receipt("R1", "1.000", "0", 1)
        assert client.post(target, headers=other, json=first).status_code == 404
        assert client.post(target, headers=owner, json=first).json()["outstanding"] == "1"
        assert client.post(target, headers=owner, json=first).json()["revision"] == 2

        def post(key):
            return client.post(target, headers=owner, json=receipt(key, "0", "1", 2, "待补交")).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(post, ("R2", "R3"))) == [201, 409]
    with client_for("automotive-sales-service-industry") as restarted:
        detail = restarted.get(item, headers=owner).json()
        assert (detail["accepted"], detail["rejected"], detail["outstanding"], detail["revision"]) == ("1", "1", "0", 3)
        assert len(detail["receipts"]) == 2
        assert restarted.get(path, headers=other).json()["records"] == []


def test_vehicle_legacy_fractional_rows_replay_without_new_writes(accounts, tmp_path):
    owner, _, _ = accounts
    path = "/api/mod/automotive-sales-service-industry/handovers"
    item = path + "/LOT-42"
    payload = {**dispatch("辆"), "expected": "2"}
    with client_for("automotive-sales-service-industry") as client:
        assert client.post(path, headers=owner, json=payload).status_code == 201
    db_path, = tmp_path.rglob("handovers.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE dispatch SET expected=2500 WHERE code='LOT-42'")
        conn.execute("INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES(?,?,?,?,?,?)",
                     ("LOT-42", "OLD", "POD-OLD", 500, 0, ""))
        original = conn.execute("SELECT * FROM receipt").fetchall()
    with client_for("automotive-sales-service-industry") as restarted:
        before = restarted.get(item, headers=owner).json()
        assert (before["expected"], before["accepted"], before["outstanding"]) == ("2.5", "0.5", "2")
        assert restarted.post(path, headers=owner, json={**payload, "expected": "2.5"}).status_code == 201
        target = item + "/receipts"
        assert restarted.post(target, headers=owner, json=receipt("OLD", "0.5", "0", 1)).status_code == 201
        assert restarted.post(target, headers=owner, json=receipt("NEW", "1", "0", 2)).status_code == 409
        assert restarted.get(item, headers=owner).json() == before
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT * FROM receipt").fetchall() == original



@pytest.mark.parametrize("mid,unit,expected,accepted,rejected", [
    ("coating-industry", "桶", "2", "1", "1"),
    ("coating-industry", "千克", "2.015", "1.005", "1.010"),
    ("accessories-packaging-industry", "件", "2", "1", "1"),
    ("accessories-packaging-industry", "箱", "2", "1", "1"),
])
def test_coating_packaging_and_weight_use_distinct_quantity_rules(accounts, mid, unit, expected, accepted, rejected):
    owner, other, employee = accounts
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    target = item + "/receipts"
    with client_for(mid) as client:
        payload = {**dispatch(unit), "expected": expected}
        if unit != "千克":
            assert client.post(path, headers=owner, json={**payload, "expected": "2.5"}).status_code == 422
        assert client.post(path, headers=owner, json=payload).status_code == 201
        if unit != "千克":
            for a, r in [("0.5", "0.5"), ("1", "0.5"), ("0.5", "1")]:
                assert client.post(target, headers=owner,
                                   json=receipt("BAD", a, r, 1, "待核对")).status_code == 422
        valid = receipt("R1", accepted, rejected, 1, "包装差异")
        assert client.post(target, headers=employee, json=valid).status_code == 403
        assert client.post(target, headers=other, json=valid).status_code == 404
        assert client.get(item, headers=owner).json()["receipts"] == []
        for _ in range(2):
            result = client.post(target, headers=owner, json=valid)
            assert result.status_code == 201, result.text
            assert result.json()["revision"] == 2
            assert result.json()["outstanding"] == "0"
    with client_for(mid) as reopened:
        detail = reopened.get(item, headers=owner).json()
        assert len(detail["receipts"]) == 1
        assert detail["unresolved_receipts"] == 1
        assert reopened.get(path, headers=other).json()["records"] == []
        assert detail["status"] == "closed_with_discrepancy"


@pytest.mark.parametrize("mid,unit", [
    ("coating-industry", "桶"),
    ("accessories-packaging-industry", "件"),
    ("accessories-packaging-industry", "箱"),
])
def test_coating_legacy_fractional_receipts_cannot_hide_in_integral_total(accounts, tmp_path, mid, unit):
    owner, _, _ = accounts
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    target = item + "/receipts"
    payload = {**dispatch(unit), "expected": "2"}
    with client_for(mid) as client:
        assert client.post(path, headers=owner, json=payload).status_code == 201
    db_path, = tmp_path.rglob("handovers.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES(?,?,?,?,?,?)",
            [("LOT-42", "OLD1", "POD-OLD1", 500, 0, ""),
             ("LOT-42", "OLD2", "POD-OLD2", 500, 0, "")],
        )
        original = conn.execute("SELECT * FROM receipt ORDER BY rowid").fetchall()
    with client_for(mid) as reopened:
        before = reopened.get(item, headers=owner).json()
        assert (before["accepted"], before["outstanding"], before["revision"]) == ("1", "1", 3)
        assert reopened.post(target, headers=owner, json=receipt("OLD1", "0.5", "0", 1)).status_code == 201
        assert reopened.post(target, headers=owner, json=receipt("NEW", "1", "0", 3)).status_code == 409
        assert reopened.get(item, headers=owner).json() == before
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT * FROM receipt ORDER BY rowid").fetchall() == original


@pytest.mark.parametrize("unit", ["件", "箱"])
def test_accessories_legacy_fractional_dispatch_replays_without_new_receipts(accounts, tmp_path, unit):
    owner, _, _ = accounts
    mid = "accessories-packaging-industry"
    path = f"/api/mod/{mid}/handovers"
    item = path + "/LOT-42"
    payload = {**dispatch(unit), "expected": "2"}
    with client_for(mid) as client:
        assert client.post(path, headers=owner, json=payload).status_code == 201
    db_path, = tmp_path.rglob("handovers.db")
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE dispatch SET expected=2500 WHERE code='LOT-42'")
        original = conn.execute("SELECT * FROM dispatch").fetchall()
    with client_for(mid) as reopened:
        before = reopened.get(item, headers=owner).json()
        assert before["expected"] == "2.5"
        assert reopened.post(path, headers=owner, json={**payload, "expected": "2.5"}).status_code == 201
        assert reopened.post(item + "/receipts", headers=owner, json=receipt("NEW", "1", "0", 1)).status_code == 409
        assert reopened.get(item, headers=owner).json() == before
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT * FROM dispatch").fetchall() == original
        assert conn.execute("SELECT COUNT(*) FROM receipt").fetchone()[0] == 0


def test_wholesale_source_totals_across_pages_and_units(accounts):
    owner, other, employee = accounts
    mid = "wholesale-distribution-industry"
    path = f"/api/mod/{mid}/handovers"
    with client_for(mid) as client:
        base = {**dispatch("件"), "expected": "2", "source_ref": "ERP-ROLLUP", "receiver": "R"}
        for i in range(51):
            response = client.post(path, headers=owner, json={**base, "code": f"D{i:02}"})
            assert response.status_code == 201, response.text
        for extra in (
            {"code": "BOX", "unit": "箱", "expected": "3"},
            {"code": "OTHER", "receiver": "OTHER", "expected": "9"},
            {"code": "OUT", "source_ref": "OTHER-ERP", "expected": "8"},
        ):
            assert client.post(path, headers=owner, json={**base, **extra}).status_code == 201
        target = path + "/D00/receipts"
        assert client.post(target, headers=owner, json=receipt("R1", "1", "1", 1, "破损")).status_code == 201
        params = {"source_ref": "ERP-ROLLUP", "receiver": "R"}
        first = client.get(path, headers=owner, params=params).json()
        assert len(first["records"]) == 50 and first["next_after"]
        totals = {row["unit"]: row for row in first["source_totals"]}
        assert totals["件"] == {"unit": "件", "dispatch_count": 51, "expected": "102",
                                "accepted": "1", "rejected": "1", "outstanding": "100",
                                "unresolved_receipts": 1}
        assert totals["箱"] == {"unit": "箱", "dispatch_count": 1, "expected": "3",
                                "accepted": "0", "rejected": "0", "outstanding": "3",
                                "unresolved_receipts": 0}
        second = client.get(path, headers=owner, params={**params, "after": first["next_after"]}).json()
        assert len(second["records"]) == 2 and second["next_after"] is None
        assert second["source_totals"] == first["source_totals"]
        assert client.get(path, headers=other, params=params).json()["source_totals"] == []
        assert client.get(path, headers=employee, params=params).status_code == 403
        assert "source_totals" not in client.get(path, headers=owner).json()
        all_receivers = client.get(path, headers=owner, params={"source_ref": "ERP-ROLLUP"}).json()
        assert next(row for row in all_receivers["source_totals"] if row["unit"] == "件")["expected"] == "111"
        assert client.post(target + "/R1/resolution", headers=owner, json={
            "outcome": "replacement_received", "evidence": "REPLACE-1", "note": "补交签收"
        }).status_code == 201
        updated = client.get(path, headers=owner, params=params).json()["source_totals"]
        assert next(row for row in updated if row["unit"] == "件") == {**totals["件"], "unresolved_receipts": 0}
