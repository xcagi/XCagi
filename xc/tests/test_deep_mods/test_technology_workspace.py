"""Installed package routes, tenant isolation, persisted transitions and business metrics."""
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.tenant import Tenant
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContextMiddleware
from app.mod_sdk.industry_seed import industry_mod_id_for, open_industry_seed_mod_ids
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.industry_entry import installed_entry
from tests.test_deep_mods.test_technology_industry_business import IDS

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def enterprise(trusted_actor, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path / "workspace"))
    # Packages are loaded below from their real manifest and host entry. Keep
    # global process installation state independent from the test-owned store.
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.ensure_mod_api_ready", lambda *a, **kw: True)
    owner = trusted_actor(tenant_id=17)
    other = trusted_actor(tenant_id=18)
    member = trusted_actor(tenant_id=17)
    with owner.factory.begin() as db:
        for actor in (owner, other):
            db.add(Tenant(id=actor.tenant_id, code=f"tenant-{actor.tenant_id}", owner_user_id=actor.user_id))
    return owner, other, member


def client_for(mod):
    directory = ROOT / "mods" / "industry" / mod
    module = installed_entry(directory, mod)
    app = FastAPI()
    app.add_middleware(ModContextMiddleware)
    module.register_fastapi_routes(app, mod)
    return TestClient(app)


def values_for(entity):
    values = {}
    for field in entity["fields"]:
        kind = field["type"]
        if kind == "reference":
            value = field["target"] + "-1"
        elif kind == "enum":
            value = field["choices"][0]
        else:
            value = {"decimal": "1", "date": "2026-12-08", "text": "ABC"}[kind]
        values[field["key"]] = value
    return values


@pytest.mark.parametrize("mod", IDS)
def test_installed_workspace_persists_each_entity_and_isolates_tenants(enterprise, mod):
    owner, other, member = enterprise
    directory = ROOT / "mods" / "industry" / mod
    assert validate_industry_manifest(directory / "manifest.json") == []
    with client_for(mod) as client:
        base = f"/api/mod/{mod}/workspace"
        config = client.get(base, headers=owner.headers)
        assert config.status_code == 200, config.text
        entities = config.json()["entities"]
        contract = json.loads((directory / "config/business.json").read_text())
        assert entities == contract["entities"]
        assert industry_mod_id_for(contract["industry_id"]) == mod and mod in open_industry_seed_mod_ids()
        for entity in entities:
            code = entity["id"] + "-1"
            body = {"code": code, "data": values_for(entity)}
            url = base + "/" + entity["id"]
            reference = next((f for f in entity["fields"] if f["type"] == "reference"), None)
            if reference:
                bad = {"code": "orphan", "data": {**body["data"], reference["key"]: "missing"}}
                assert client.post(url, headers=owner.headers, json=bad).status_code == 422
            created = client.post(url, headers=owner.headers, json=body)
            assert created.status_code == 201, created.text
            assert created.json()["metrics"] == {key: "1" for key in entity.get("metrics", {})}
            assert client.post(url, headers=owner.headers, json=body).json() == created.json()
            assert client.get(url, headers=other.headers).json()["records"] == []
            assert client.get(url, headers=member.headers).status_code == 403
            if reference:
                key = reference["key"]
                params = {"ref_field": key, "ref_code": body["data"][key]}
                assert client.get(url, headers=owner.headers, params=params).json()["records"] == [created.json()]
                assert client.get(url, headers=other.headers, params=params).json()["records"] == []
                assert client.get(url, headers=owner.headers,
                                  params={**params, "ref_code": "missing"}).json()["records"] == []
    with client_for(mod) as restarted:
        for entity in entities:
            url = base + "/" + entity["id"]
            row, = restarted.get(url, headers=owner.headers).json()["records"]
            assert (row["status"], row["revision"]) == (entity["statuses"][0], 1)
            assert row["data"] == values_for(entity)
        # Keep prerequisites active until their dependants have completed. For
        # example, licensing must remain verified while distribution is released.
        defer_final = {"projects", "platform_users", "subjects", "clients", "rights", "network_resources", "compute"}
        deferred = []
        for entity in entities:
            endpoint = base + "/" + entity["id"] + "/" + entity["id"] + "-1/advance"
            for revision, status in enumerate(entity["statuses"][1:], 1):
                if entity["id"] in defer_final and status == entity["statuses"][-1]:
                    deferred.append((endpoint, revision, status))
                    continue
                response = restarted.patch(endpoint, headers=owner.headers, json={"revision": revision})
                assert response.status_code == 200 and response.json()["status"] == status, response.text
        for endpoint, revision, status in deferred:
            response = restarted.patch(endpoint, headers=owner.headers, json={"revision": revision})
            assert response.status_code == 200 and response.json()["status"] == status, response.text
    with client_for(mod) as reopened:
        for entity in entities:
            row, = reopened.get(base + "/" + entity["id"], headers=owner.headers).json()["records"]
            assert row["status"] == entity["statuses"][-1]
            assert row["revision"] == len(entity["statuses"])


def test_software_delivery_requires_verified_passing_test(enterprise):
    owner, _, _ = enterprise
    mod = "software-information-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        client.headers.update(owner.headers)
        entities = client.get(base).json()["entities"]
        for entity in entities:
            body = {"code": entity["id"] + "-1", "data": values_for(entity)}
            assert client.post(f"{base}/{entity['id']}", json=body).status_code == 201

        def advance(entity, revision, code=None):
            return client.patch(f"{base}/{entity}/{code or entity + '-1'}/advance", json={"revision": revision})

        assert advance("deliveries", 1).status_code == 422
        assert advance("requirements", 1).status_code == 422
        for entity, revision in [("projects", 1), ("requirements", 1), ("development", 1), ("development", 2)]:
            assert advance(entity, revision).status_code == 200
        test_data = values_for(next(e for e in entities if e["id"] == "tests"))
        body = {"code": "failed-case", "data": {**test_data, "outcome": "fail"}}
        assert client.post(base + "/tests", json=body).status_code == 201
        assert advance("tests", 1, "failed-case").status_code == 200
        assert advance("tests", 2, "failed-case").status_code == 422
        assert advance("tests", 1).status_code == 200
        assert advance("tests", 2).json()["status"] == "verified"
        assert advance("deliveries", 1).json()["status"] == "submitted"
        assert advance("deliveries", 1).status_code == 409
        assert advance("deliveries", 2).json()["status"] == "accepted"
    with client_for(mod) as restarted:
        row, = restarted.get(base + "/deliveries", headers=owner.headers).json()["records"]
        assert row["revision"] == 3 and row["status"] == "accepted"

def test_project_acceptance_is_scoped_to_completed_work_and_preserves_replays(enterprise):
    owner, _, _ = enterprise
    mod = "software-information-industry"
    with client_for(mod) as client:
        client.headers.update(owner.headers)
        base = f"/api/mod/{mod}/workspace"
        entities = client.get(base).json()["entities"]

        def create(entity, code, **values):
            return client.post(f"{base}/{entity['id']}", json={"code": code, "data": {**values_for(entity), **values}})

        def advance(entity, code, revision):
            return client.patch(f"{base}/{entity}/{code}/advance", json={"revision": revision})

        project, requirement, development, test, delivery = entities
        for code in ("projects-1", "empty"):
            assert create(project, code).status_code == 201
            assert advance("projects", code, 1).status_code == 200
            assert advance("projects", code, 2).status_code == 409
        for entity in (requirement, development, test, delivery):
            assert create(entity, entity["id"] + "-1").status_code == 201
            assert advance("projects", "projects-1", 2).status_code == 409
        for entity in (requirement, development, test, delivery):
            for revision in (1, 2):
                assert advance(entity["id"], entity["id"] + "-1", revision).status_code == 200
        assert advance("projects", "empty", 2).status_code == 409
        assert advance("projects", "projects-1", 2).json()["status"] == "accepted"
        assert create(requirement, "late").status_code == 409
        assert create(development, "late-change").status_code == 409
        assert create(requirement, "requirements-1").status_code == 201
        assert len(client.get(base + "/requirements").json()["records"]) == 1
