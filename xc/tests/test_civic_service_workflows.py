"""Exercise administrative service workflows against a fresh enterprise workspace."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.auth import dependencies
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from app.mod_sdk.industry_seed import industry_mod_id_for
from tests.fixtures.industry_entry import installed_entry

ROOT = Path(__file__).resolve().parents[1]
PACKS = ("医疗健康", "教育", "养老护理", "社会服务", "政府事业", "社会组织", "园区运营", "公用设施")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    actor = SimpleNamespace(is_active=True, tenant_id=10, is_owner=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: actor)
    monkeypatch.setattr(
        construction_business,
        "enterprise_intelligence_scope",
        lambda user: (f"tenant:{user.tenant_id}", user.is_owner),
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)

    def open_industry(industry):
        mid = industry_mod_id_for(industry)
        root = ROOT / "mods/industry" / mid
        assert validate_industry_manifest(root / "manifest.json") == []
        module = installed_entry(root, mid)
        app = FastAPI()

        @app.middleware("http")
        async def mod_context(request, call_next):
            request.state.mod_context = ModContext(mod_id=mid)
            return await call_next(request)

        module.register_fastapi_routes(app, mid)
        client = TestClient(app)
        prefix = f"/api/mod/{mid}/workspace"
        sections = client.get(prefix).json()["sections"]
        return client, prefix, sections, actor

    return open_industry


def document(section, code=None, **overrides):
    data = {}
    for field in section["fields"]:
        key = field["key"]
        value = {
            "positive_integer": "2",
            "money": "10.25",
            "positive": "3.5",
            "date": "2027-02-07",
            "datetime": "2027-02-07T10:00:00+08:00"
            if key == "start"
            else "2027-02-07T11:00:00+08:00",
        }.get(field["type"], "A1")
        data[key] = field.get("ref") or field.get("choices", [value])[0]
    return {"code": code or section["id"], "title": section["label"], "data": {**data, **overrides}}


@pytest.mark.parametrize("industry", PACKS)
def test_persisted_closeout_with_linked_evidence(workspace, industry):
    client, base, sections, actor = workspace(industry)
    for section in sections:
        url = base + "/" + section["id"]
        doc = document(section)
        if field := next((f for f in section["fields"] if f.get("ref")), None):
            invalid = document(section, **{field["key"]: "missing"})
            assert client.post(url, json=invalid).status_code == 422
        assert client.post(url, json=doc).status_code == 201
        assert client.post(url, json=doc).status_code == 201
        if field:
            params = {"ref_field": field["key"], "ref_code": doc["data"][field["key"]]}
            assert [r["code"] for r in client.get(url, params=params).json()["records"]] == [
                doc["code"]
            ]
            assert client.get(url, params={**params, "ref_code": "missing"}).json()["records"] == []
        if section.get("unique_fields"):
            assert client.post(url, json={**doc, "code": "alternate"}).status_code == 409
    for section in sections:
        if section.get("complete_with"):
            url = f"{base}/{section['id']}/{section['id']}/advance"
            for revision in range(1, len(section["states"]) - 1):
                assert client.patch(url, json={"revision": revision}).status_code == 200
            assert (
                client.patch(url, json={"revision": len(section["states"]) - 1}).status_code == 409
            )
    for section in reversed(sections):
        url = f"{base}/{section['id']}"
        row = client.get(url).json()["records"][0]
        for revision in range(row["revision"], len(section["states"])):
            assert (
                client.patch(
                    url + "/" + row["code"] + "/advance", json={"revision": revision}
                ).status_code
                == 200
            )
    restarted, base, _, _ = workspace(industry)
    for section in sections:
        rows = restarted.get(base + "/" + section["id"]).json()["records"]
        assert len(rows) == 1 and rows[0]["stage"] == len(section["states"]) - 1
    actor.tenant_id = 20
    assert restarted.get(base + "/" + sections[0]["id"]).json()["records"] == []
    actor.is_owner = False
    assert restarted.get(base).status_code == 403


@pytest.mark.parametrize("industry", ("医疗健康", "教育", "养老护理", "园区运营"))
def test_each_exclusive_resource_conflicts_with_equivalent_utc_period(workspace, industry):
    client, base, (master, booking, _), _actor = workspace(industry)
    for code in (master["id"], "OTHER"):
        assert (
            client.post(
                f"{base}/{master['id']}",
                json=document(master, code, **{master["fields"][0]["key"]: code}),
            ).status_code
            == 201
        )
    url = base + "/" + booking["id"]
    assert client.post(url, json=document(booking)).status_code == 201
    resource_keys = booking["period"]["exclusive_resources"]
    for held in resource_keys:
        values = {key: "OTHER" for key in resource_keys if key != held}
        other = document(booking, "NEXT", start="2027-02-07T02:15:00Z", **values)
        assert client.post(url, json=other).status_code == 409
    assert client.patch(f"{url}/{booking['id']}/cancel", json={"revision": 1}).status_code == 200
    assert client.post(url, json=document(booking, "REBOOK")).status_code == 201


@pytest.mark.parametrize("industry", ("社会组织", "社会服务", "政府事业"))
def test_concurrent_capacity_and_exact_budget(workspace, industry):
    client, base, (parent, child, _), _actor = workspace(industry)
    maximum = {"budget": "10.23"} if industry == "政府事业" else {"capacity": "1"}
    if "capacity" in maximum:
        assert (
            client.post(f"{base}/{parent['id']}", json=document(parent, capacity="1.5")).status_code
            == 422
        )
    assert (
        client.post(f"{base}/{parent['id']}", json=document(parent, **maximum)).status_code == 201
    )
    url = f"{base}/{child['id']}"

    def reserve(code):
        values = (
            {"amount": "10.23", "voucher_ref": code}
            if industry == "政府事业"
            else {"participant": code}
        )
        return client.post(url, json=document(child, code, **values))

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(reserve, ("A", "B")))
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert len(client.get(url).json()["records"]) == 1
    if industry == "政府事业":
        assert (
            client.post(
                url, json=document(child, "EXTRA", amount="0.01", voucher_ref="EXTRA")
            ).status_code
            == 409
        )


def test_class_capacity_per_session(workspace):
    client, base, (course, session, roster), _actor = workspace("教育")
    assert client.post(base + "/courses", json=document(course)).status_code == 201
    assert client.post(base + "/sessions", json=document(session, capacity="1")).status_code == 201
    url = base + "/roster"
    assert client.post(url, json=document(roster)).status_code == 201
    assert client.post(url, json=document(roster, "another", student="OTHER")).status_code == 409


@pytest.mark.parametrize("industry", ("社会组织", "社会服务"))
def test_cancel_enrollment_before_attendance_releases_place(workspace, industry):
    client, base, (event, enrollment, attendance), _actor = workspace(industry)
    assert client.post(base + "/events", json=document(event, capacity="1")).status_code == 201
    url = base + "/enrollments"
    assert client.post(url, json=document(enrollment)).status_code == 201
    assert client.patch(url + "/enrollments/cancel", json={"revision": 1}).status_code == 200
    assert (
        client.post(url, json=document(enrollment, "replacement", participant="OTHER")).status_code
        == 201
    )
    assert (
        client.post(
            base + "/attendance", json=document(attendance, enrollment="replacement")
        ).status_code
        == 201
    )
    assert client.patch(url + "/replacement/cancel", json={"revision": 1}).status_code == 409
