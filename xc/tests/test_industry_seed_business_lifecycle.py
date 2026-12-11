"""Install selected enterprise seeds and transact through the host's actual Mod middleware."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
def specialist_packages():
    from app.mod_sdk.industry_baseline import build_onboarding_industry_catalog

    catalog = build_onboarding_industry_catalog()
    packages = [row["mod_id"] for row in catalog["open_packages"] if row["industry_id"] != "通用"]
    assert len(packages) == len(set(packages)) == 62
    return packages


def test_ecommerce_pending_dispatch_pages(tmp_path):
    from app.mod_sdk.ecommerce_fulfillment import read_review
    from app.mod_sdk.industry_handover import transaction

    with transaction(tmp_path / "handovers.db") as conn:
        for i in range(53):
            conn.execute(
                "INSERT INTO dispatch(code,subject,source_ref,receiver,expected,unit) VALUES(?,?,?,?,?,?)",
                (f"A{i:03}", "SKU-7", "ERP-1", "自提点", 5000, "件"),
            )
        for code, source, unit in (("B", "ERP-10", "单"), ("C", "ERP-1", "件"), ("D", "ERP-1", "件")):
            conn.execute(
                "INSERT INTO dispatch(code,subject,source_ref,receiver,expected,unit) VALUES(?,?,?,?,?,?)",
                (code, "SKU-7", source, "自提点", 5000, unit),
            )
        conn.execute("INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES('C','P','POD',5000,0,'')")
        conn.execute("INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES('D','P','POD',3000,1000,'缺件')")
        first = read_review(conn, "ERP-1", 0)
        assert len(first["pending_dispatches"]) == 50
        assert first["next_pending_after"] == "A049"
        second = read_review(conn, "ERP-1", 0, first["next_pending_after"])
        assert [row["dispatch_code"] for row in second["pending_dispatches"]] == ["A050", "A051", "A052", "D"]
        assert second["next_pending_after"] is None
        assert second["pending_dispatches"][-1]["outstanding"] == "1"
        assert first["unresolved"] == second["unresolved"]
        assert first["unit_totals"] == second["unit_totals"]
        assert read_review(conn, "ERP-1", 999)["pending_dispatches"] == first["pending_dispatches"]
        assert [row["dispatch_code"] for row in read_review(conn, "ERP-10", 0)["pending_dispatches"]] == ["B"]
        assert read_review(conn, "ERP", 0)["pending_dispatches"] == []
        boundary = read_review(conn, "ERP-1", 0, "A003")
        assert len(boundary["pending_dispatches"]) == 50 and boundary["next_pending_after"] is None


def test_real_enterprise_seed_lifecycle(tmp_path):
    # The host factory, Mod registry and enterprise identity cache have process scope.
    # A new process gives the test a truly empty installation and its own database.
    # In a packaged host there is no repository mods/ fallback. Model that directory
    # layout with a separate import root; the industry pool still contains the real source files.
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    shutil.copytree(ROOT / "app", runtime / "app", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "config", runtime / "config")
    env = os.environ.copy()
    env.update(
        PYTHONPATH=os.pathsep.join((str(runtime), str(ROOT))), DATABASE_URL=f"sqlite:///{tmp_path}/host.db",
        WORKSPACE_ROOT=str(tmp_path / "workspace"), XCAGI_DATA_DIR=str(tmp_path / "data"),
        MODEL_USAGE_LEDGER_PATH=str(tmp_path / "usage.json"), XCAGI_PRODUCT_SKU="enterprise",
        XCAGI_MODS_ROOT=str(tmp_path / "mods"), XCAGI_BUNDLED_MODS_DIR=str(tmp_path / "host-bundle"),
        XCAGI_INDUSTRY_SEEDS_DIR=str(tmp_path / "industry-seeds"), XCAGI_DESKTOP_FAST_START="1",
    )
    run = subprocess.run([sys.executable, __file__, str(tmp_path)], env=env, cwd=tmp_path,
                         capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stderr[-8000:] + run.stdout[-1500:]


def prepare_bundles(root, packages):
    from app.mod_sdk.mod_source_paths import mod_source_dir
    from app.mod_sdk.product_skus import bundled_mod_ids_for_sku

    # Both native packagers source their seed list from this build-time program.
    build_ids = json.loads(subprocess.check_output(
        [sys.executable, str(ROOT / "scripts/package/read-open-industry-seed-ids.py")], text=True,
    ))
    assert set(packages) <= set(build_ids)
    source_roots = (("host-bundle", bundled_mod_ids_for_sku("enterprise")), ("industry-seeds", build_ids))
    for dirname, ids in source_roots:
        pool = root / dirname
        pool.mkdir()
        for mod_id in ids:
            source = mod_source_dir(mod_id, repo_root=ROOT)
            assert source is not None, mod_id
            shutil.copytree(source, pool / mod_id)
    employee = Path("_employees/xcagi-host-foundation-employee")
    shutil.copytree(ROOT / "mods" / employee, root / "host-bundle" / employee)
    (root / "mods").mkdir()


def create_sessions():
    from app.db import get_host_engine
    from app.db.models.tenant import Tenant
    from app.db.models.user import Session as LoginSession
    from app.db.models.user import User
    from app.infrastructure.session.session_manager import SessionManager

    host = get_host_engine()
    for table in (User.__table__, Tenant.__table__, LoginSession.__table__):
        table.create(host)
    with host.begin() as conn:
        for actor, tenant in ((1, 1), (2, 2), (3, 1)):
            conn.execute(User.__table__.insert(), dict(id=actor, username=f"fixture-{actor}",
                         tenant_id=tenant, password="disabled", role="user", tier="enterprise", is_active=True))
            if actor == tenant:
                conn.execute(Tenant.__table__.insert(), dict(id=tenant, owner_user_id=actor,
                             name=f"fixture-{tenant}", code=f"TEST-{tenant}", is_active=True))
    return {i: SessionManager().create_session(i)["session_id"] for i in (1, 2, 3)}


def create_workspace_record(request, base, code):
    workspace = request("GET", base + "/workspace")
    # Technology packages use entity contracts. The other record workspaces use sections.
    technology = "entities" in workspace
    section = (workspace["entities"] if technology else workspace["sections"])[0]
    assert section["fields"] and not any(field.get("ref") for field in section["fields"])
    values = {}
    for field in section["fields"]:
        kind = field["type"]
        if kind == "enum":
            value = field["choices"][0]
        elif kind == "date":
            value = "2027-01-11" if field["key"] == section.get("period", {}).get("end") else "2027-01-10"
        elif kind in ("money", "decimal", "positive", "positive_integer"):
            value = "10"
        else:
            assert kind == "text", field
            value = "TEST-REF"
        values[field["key"]] = value
    body = {"code": code, "data": values}
    if not technology:
        body["title"] = section["label"]
    path = f"{base}/workspace/{section['id']}"
    request("POST", path, body=body, status=201)
    return path


def run_host(root):
    packages = specialist_packages()
    prepare_bundles(root, packages)
    sessions = create_sessions()
    from fastapi.testclient import TestClient

    from app.enterprise.mod_entitlements import enterprise_mod_filter_active
    from app.fastapi_app import get_fastapi_app
    from app.fastapi_routes.mod_store_routes import router
    from app.fastapi_routes.spa_fallback import ensure_spa_fallback_last
    from app.infrastructure.mods.mod_manager import get_mod_manager

    assert enterprise_mod_filter_active()
    app = get_fastapi_app()
    # Desktop fast-start defers the business router catalogue. Register just its real store
    # router without starting unrelated background services or changing Mod admission.
    app.include_router(router, prefix="/api/mod-store")
    ensure_spa_fallback_last(app)
    client = TestClient(app)
    client.get("/api/health")

    def request(method, path, *, body=None, actor=1, status=200):
        headers = {"X-Session-ID": sessions[actor]} if actor else {}
        if token := client.cookies.get("csrf_token"):
            headers["X-CSRF-Token"] = token
        response = client.request(method, path, headers=headers, json=body)
        if response.status_code == 429:
            # A 62-package installation sweep can exceed the host's shared minute quota.
            # Honor the reported wait without disabling the middleware or switching clients.
            wait = int(response.json()["retry_after"])
            assert 0 <= wait <= 120, (path, wait)
            time.sleep(wait + 1)
            response = client.request(method, path, headers=headers, json=body)
        assert response.status_code == status, (method, path, response.status_code, response.text)
        return response.json()

    foundation = request("POST", "/api/mod-store/install-host-foundation")
    assert foundation["success"], foundation
    assert get_mod_manager().get_mod("xcagi-erp-domain-bridge") is not None
    assert set(packages).isdisjoint(mod.id for mod in get_mod_manager().list_loaded_mods())
    installed = {}
    for index, mid in enumerate(packages, start=1):
        code = f"CASE-{index:02d}"
        assert mid not in {mod.id for mod in get_mod_manager().list_loaded_mods()}
        assert not (root / "mods" / mid).exists()
        installation = request("POST", "/api/mod-store/install-industry-seed", body={"mod_id": mid})
        assert installation["success"] and installation["data"]["status"] == "seeded", installation
        assert installation["data"]["loaded"] is True
        assert (root / "mods" / mid / "manifest.json").is_file()
        base = f"/api/mod/{mid}"
        present = {path.name for path in (root / "mods").iterdir()}
        expected = set(installed) | {mid}
        assert present.intersection(packages) == expected, (mid, present.intersection(packages) ^ expected)
        manifest = json.loads((root / "mods" / mid / "manifest.json").read_text(encoding="utf-8"))
        assert any(item["path"].startswith(f"/mod/{mid}/") for item in manifest["frontend"]["menu"])
        if "quantity_handover" in manifest:
            listing = base + "/handovers"
            schema = request("GET", listing)
            assert schema["records"] == [] and schema["workflow"] == manifest["quantity_handover"]
            unit = schema["workflow"]["units"][0]
            request("POST", listing, status=201, body=dict(code=code, subject="货号7",
                    source_ref="ERP-100", receiver="经销商仓库", expected="5", unit=unit))
            if mid == "wholesale-distribution-industry":
                request("POST", f"{listing}/{code}/receipts", status=201, body=dict(code="POD",
                        evidence="外部收货回单-1", accepted="5", rejected="0", revision=1))
                result = request("GET", f"{listing}/{code}")
                assert result["outstanding"] == "0" and result["receipts"][0]["code"] == "POD"
            if mid == "ecommerce-retail-industry":
                review = base + "/fulfillment-review"
                request("POST", listing, status=201, body=dict(code="OTHER", subject="SKU-8",
                        source_ref="ERP-1000", receiver="自提点", expected="2", unit="单"))
                request("POST", f"{listing}/{code}/receipts", status=201, body=dict(code="POD",
                        evidence="签收凭证1", accepted="2", rejected="1", reason="缺件", revision=1))
                request("POST", f"{listing}/{code}/receipts", status=201, body=dict(code="POD2",
                        evidence="签收凭证2", accepted="1", rejected="0", revision=2))
                report = request("GET", review)
                assert {x["unit"]: x["expected"] for x in report["unit_totals"]} == {"件": "5", "单": "2"}
                exact = request("GET", review + "?source_ref=ERP-100")
                total, = exact["unit_totals"]
                assert (total["expected"], total["accepted"], total["rejected"], total["outstanding"],
                        total["pending_dispatches"], total["unresolved_receipts"]) == ("5", "3", "1", "1", 1, 1)
                pending, = exact["pending_dispatches"]
                assert (pending["dispatch_code"], pending["source_ref"], pending["subject"],
                        pending["receiver"], pending["outstanding"]) == (code, "ERP-100", "货号7", "经销商仓库", "1")
                assert exact["next_pending_after"] is None
                assert request("GET", review, actor=2)["pending_dispatches"] == []
                request("GET", review + "?pending_after=bad%20code", status=422)
                evidence, = exact["unresolved"]
                assert (evidence["dispatch_code"], evidence["receipt_code"], evidence["evidence"]) == (code, "POD", "签收凭证1")
                assert request("GET", review + "?source_ref=ERP-10")["unit_totals"] == []
                assert request("GET", review, actor=2)["unit_totals"] == []
                request("GET", review, actor=3, status=403)
                request("GET", review, actor=None, status=401)
                request("POST", f"{listing}/{code}/receipts/POD/resolution", status=201,
                        body=dict(outcome="return_confirmed", evidence="退回凭证1", note="确认退回"))
                settled = request("GET", review + "?source_ref=ERP-100")
                assert settled["unresolved"] == [] and settled["unit_totals"][0]["rejected"] == "1"
                assert settled["pending_dispatches"][0]["outstanding"] == "1"
                request("POST", f"{listing}/{code}/receipts", status=201, body={"code": "POD3",
                        "evidence": "签收凭证3", "accepted": "1", "rejected": "0", "revision": 3})
                assert request("GET", review + "?source_ref=ERP-100")["pending_dispatches"] == []
            request("GET", f"{listing}/{code}", actor=2, status=404)
        elif mid == "software-information-industry":
            listing = base + "/workspace/projects"
            request("POST", listing, status=201, body=dict(code=code, data=dict(name="项目",
                    customer_ref="ERP-C", due_on="2027-01-10", budget="100.00")))
            assert request("PATCH", f"{listing}/{code}/advance", body={"revision": 1})["status"] == "active"
        elif mid in ("business-services-industry", "healthcare-service-industry"):
            section, values = (
                ("engagements", dict(customer_ref="ERP-C", contract_ref="CON-1", scope="交付", assignee="A"))
                if mid == "business-services-industry"
                else ("intake", dict(external_ref="REF-1", consent_ref="AUTH-1"))
            )
            listing = f"{base}/workspace/{section}"
            request("POST", listing, status=201, body=dict(code=code, title="TEST", data=values))
        else:
            listing = create_workspace_record(request, base, code)
        assert request("GET", listing)["records"][0]["code"] == code
        assert mid in get_mod_manager()._http_routes_registered
        assert request("GET", listing, actor=2)["records"] == []
        if mid in ("business-services-industry", "healthcare-service-industry", "wholesale-distribution-industry",
                   "software-information-industry"):
            request("GET", listing, actor=3, status=403)
            request("GET", listing, actor=None, status=401)
        installed[mid] = (listing, code)

    # Additional explicit installations must preserve both the earlier serving routes and their data.
    for mid, (listing, code) in installed.items():
        assert request("GET", listing)["records"][0]["code"] == code, mid
        assert request("GET", listing, actor=2)["records"] == [], mid


if __name__ == "__main__":
    run_host(Path(sys.argv[1]))
