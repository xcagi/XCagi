"""Installed package routes, tenant isolation, persisted transitions and business metrics."""
import json
from concurrent.futures import ThreadPoolExecutor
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


@pytest.mark.parametrize("first,second,budget,expected", [
    ("60", "60", "100", 422),
    ("60", "40", "100", 200),
    ("0.1", "0.2", "0.3", 200),
    ("100", "1e-35", "100", 422),
    ("60", "60", "100", None),  # concurrent approvals
])
def test_advertising_commitments_share_only_their_own_plan_budget(
    enterprise, first, second, budget, expected
):
    owner, other, _ = enterprise
    mod = "advertising-creative-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        entities = {e["id"]: e for e in client.get(base, headers=owner.headers).json()["entities"]}

        def create(headers, entity, code, **changes):
            data = {**values_for(entities[entity]), **changes}
            response = client.post(
                f"{base}/{entity}", headers=headers, json={"code": code, "data": data}
            )
            assert response.status_code == 201, response.text

        def advance(headers, entity, code, revision=1):
            return client.patch(
                f"{base}/{entity}/{code}/advance", headers=headers, json={"revision": revision}
            )

        def seed(headers, plan):
            customer, asset = plan + "-client", plan + "-asset"
            create(headers, "clients", customer)
            assert advance(headers, "clients", customer).status_code == 200
            create(headers, "plans", plan, client_id=customer, budget=budget)
            for revision in (1, 2):
                assert advance(headers, "plans", plan, revision).status_code == 200
            create(headers, "assets", asset, plan_id=plan)
            for revision in (1, 2):
                assert advance(headers, "assets", asset, revision).status_code == 200

        def placement(headers, plan, code, amount):
            create(headers, "placements", code, plan_id=plan,
                   asset_id=plan + "-asset", planned_spend=amount)

        seed(owner.headers, "p1")
        placement(owner.headers, "p1", "a", first)
        placement(owner.headers, "p1", "b", second)
        if expected is None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(
                    lambda code: advance(owner.headers, "placements", code).status_code, ("a", "b")
                ))
            assert sorted(results) == [200, 422]
        else:
            assert advance(owner.headers, "placements", "a").status_code == 200
            assert advance(owner.headers, "placements", "a", 2).status_code == 200
            assert advance(owner.headers, "placements", "b").status_code == expected

        # Same record identifiers in another tenant and a separate plan are independent.
        seed(owner.headers, "p2")
        placement(owner.headers, "p2", "c", budget)
        assert advance(owner.headers, "placements", "c").status_code == 200
        seed(other.headers, "p1")
        placement(other.headers, "p1", "a", budget)
        assert advance(other.headers, "placements", "a").status_code == 200

    with client_for(mod) as restarted:
        rows = {row["code"]: row for row in restarted.get(
            f"{base}/placements", headers=owner.headers
        ).json()["records"]}
        if expected is None:
            assert sorted((rows[code]["status"], rows[code]["revision"]) for code in ("a", "b")) == [
                ("approved", 2), ("planned", 1)
            ]
        else:
            assert (rows["a"]["status"], rows["a"]["revision"]) == ("reported", 3)
            assert (rows["b"]["status"], rows["b"]["revision"]) == (
                ("approved", 2) if expected == 200 else ("planned", 1)
            )

@pytest.mark.parametrize("pass_registered_first,pass_executed_first,legacy,scope", [
    (True, False, False, "same"), (False, True, False, "same"), (False, False, True, "same"),
    (True, False, False, "other_case"), (True, False, False, "other_change"),
    (True, False, False, "other_project"), (True, False, False, "concurrent"),
])
def test_project_uses_execution_order_for_verified_retest(
    enterprise, tmp_path, pass_registered_first, pass_executed_first, legacy, scope
):
    import sqlite3
    from contextlib import closing

    owner, other, _ = enterprise
    mod = "software-information-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        client.headers.update(owner.headers)
        entities = {e["id"]: e for e in client.get(base).json()["entities"]}

        def create(kind, code, **overrides):
            values = {**values_for(entities[kind]), **overrides}
            response = client.post(f"{base}/{kind}", json={"code": code, "data": values})
            assert response.status_code == 201, response.text

        def advance(kind, code, revision):
            response = client.patch(f"{base}/{kind}/{code}/advance", json={"revision": revision})
            assert response.status_code == 200, response.text

        for kind, revisions in (("projects", 1), ("requirements", 2), ("development", 2)):
            create(kind, kind + "-1")
            for revision in range(1, revisions + 1):
                advance(kind, kind + "-1", revision)
        if scope in {"other_change", "other_project"}:
            requirement = "requirements-1"
            if scope == "other_project":
                create("projects", "project-b")
                advance("projects", "project-b", 1)
                create("requirements", "requirement-b", project_id="project-b")
                for revision in (1, 2):
                    advance("requirements", "requirement-b", revision)
                requirement = "requirement-b"
            create("development", "change-b", requirement_id=requirement)
            for revision in (1, 2):
                advance("development", "change-b", revision)
        fail = "failed-case"
        passed = "tests-1"
        for code in ((passed, fail) if pass_registered_first else (fail, passed)):
            changes = {}
            if code == passed and scope == "other_case":
                changes["case_id"] = "another-case"
            if code == passed and scope in {"other_change", "other_project"}:
                changes["development_id"] = "change-b"
            create("tests", code, outcome="pass" if code == passed else "fail", **changes)
        for code in ((passed, fail) if pass_executed_first else (fail, passed)):
            if code == fail and scope == "concurrent":
                with ThreadPoolExecutor(max_workers=2) as pool:
                    statuses = list(pool.map(lambda _: client.patch(
                        f"{base}/tests/{fail}/advance", json={"revision": 1}
                    ).status_code, range(2)))
                assert sorted(statuses) == [200, 409]
            else:
                advance("tests", code, 1)
            if code == passed:
                advance("tests", passed, 2)
        create("deliveries", "deliveries-1")
        for revision in (1, 2):
            advance("deliveries", "deliveries-1", revision)

    if legacy:
        # Restore the original schema with both pieces of business evidence intact.
        (database,) = (tmp_path / "workspace").rglob("business.db")
        with closing(sqlite3.connect(database)) as conn, conn:
            conn.execute("DROP INDEX business_test_execution_order")
            conn.execute("ALTER TABLE business_records DROP COLUMN executed_seq")
    with client_for(mod) as restarted:
        url = base + "/projects/projects-1/advance"
        assert restarted.patch(url, json={"revision": 2}, headers=other.headers).status_code == 404
        response = restarted.patch(url, json={"revision": 2}, headers=owner.headers)
        blocked = pass_executed_first or legacy or scope.startswith("other_")
        assert response.status_code == (409 if blocked else 200), response.text
        rows = restarted.get(base + "/projects", headers=owner.headers).json()["records"]
        row = next(row for row in rows if row["code"] == "projects-1")
        assert row["revision"] == (2 if blocked else 3)
        assert "executed_seq" not in row


@pytest.mark.parametrize("executed", [False, True])
def test_research_subject_closure_preserves_experiment_lifecycle(enterprise, executed):
    owner, other, member = enterprise
    mod = "research-technology-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        entities = {e["id"]: e for e in client.get(base, headers=owner.headers).json()["entities"]}

        def create(headers, kind, code, **changes):
            body = {"code": code, "data": {**values_for(entities[kind]), **changes}}
            return client.post(f"{base}/{kind}", headers=headers, json=body)

        def advance(headers, kind, code, revision):
            return client.patch(
                f"{base}/{kind}/{code}/advance", headers=headers, json={"revision": revision}
            )

        for headers, code in (
            (owner.headers, "subjects-1"), (owner.headers, "unrelated"), (other.headers, "subjects-1")
        ):
            assert create(headers, "subjects", code).status_code == 201
            assert advance(headers, "subjects", code, 1).status_code == 200

        assert create(owner.headers, "experiments", "experiments-1").status_code == 201
        assert create(other.headers, "experiments", "experiments-1").status_code == 201
        if executed:
            assert advance(owner.headers, "experiments", "experiments-1", 1).status_code == 200
        assert advance(owner.headers, "subjects", "subjects-1", 2).status_code == 409
        assert advance(owner.headers, "subjects", "unrelated", 2).status_code == 200
        assert advance(member.headers, "subjects", "subjects-1", 2).status_code == 403

    with client_for(mod) as restarted:
        def advance(kind, code, revision):
            return restarted.patch(
                f"{base}/{kind}/{code}/advance", headers=owner.headers, json={"revision": revision}
            )

        rows = restarted.get(f"{base}/subjects", headers=owner.headers).json()["records"]
        subject = next(row for row in rows if row["code"] == "subjects-1")
        assert (subject["status"], subject["revision"]) == ("approved", 2)
        if not executed:
            assert advance("experiments", "experiments-1", 1).status_code == 200
        assert advance("experiments", "experiments-1", 2).json()["status"] == "verified"
        assert advance("subjects", "subjects-1", 2).json()["status"] == "closed"
        body = {"code": "experiments-1", "data": values_for(entities["experiments"])}
        replay = restarted.post(f"{base}/experiments", headers=owner.headers, json=body)
        assert replay.status_code == 201 and replay.json()["status"] == "verified"
        late = restarted.post(
            f"{base}/experiments", headers=owner.headers, json={**body, "code": "late"}
        )
        assert late.status_code == 409
        rows = restarted.get(f"{base}/experiments", headers=owner.headers).json()["records"]
        assert [(row["code"], row["revision"]) for row in rows] == [("experiments-1", 3)]
        # The other enterprise's same identifiers still have their own lifecycle.
        other_rows = restarted.get(f"{base}/subjects", headers=other.headers).json()["records"]
        assert other_rows[0]["status"] == "approved"
        assert restarted.patch(
            f"{base}/subjects/subjects-1/advance", headers=other.headers, json={"revision": 2}
        ).status_code == 409


def test_research_closure_and_experiment_creation_are_atomic(enterprise):
    owner, _, _ = enterprise
    mod = "research-technology-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        client.headers.update(owner.headers)
        entities = {e["id"]: e for e in client.get(base).json()["entities"]}
        for index in range(5):
            code = f"subject-{index}"
            assert client.post(
                f"{base}/subjects", json={"code": code, "data": values_for(entities["subjects"])}
            ).status_code == 201
            endpoint = f"{base}/subjects/{code}/advance"
            assert client.patch(endpoint, json={"revision": 1}).status_code == 200
            data = {**values_for(entities["experiments"]), "subject_id": code}
            with ThreadPoolExecutor(max_workers=2) as pool:
                close = pool.submit(client.patch, endpoint, json={"revision": 2})
                create = pool.submit(
                    client.post, f"{base}/experiments", json={"code": code, "data": data}
                )
                pair = (close.result().status_code, create.result().status_code)
            assert pair in {(409, 201), (200, 409)}
            rows = client.get(f"{base}/experiments", params={
                "ref_field": "subject_id", "ref_code": code,
            }).json()["records"]
            assert len(rows) == int(pair[1] == 201)
            subjects = client.get(f"{base}/subjects").json()["records"]
            subject = next(row for row in subjects if row["code"] == code)
            assert subject["status"] == ("closed" if pair[0] == 200 else "approved")


def test_software_requires_approved_requirement_and_started_development(enterprise):
    owner, other, member = enterprise
    mod = "software-information-industry"
    base = f"/api/mod/{mod}/workspace"
    with client_for(mod) as client:
        entities = {e["id"]: e for e in client.get(base, headers=owner.headers).json()["entities"]}

        def create(kind, **changes):
            body = {"code": kind + "-1", "data": {**values_for(entities[kind]), **changes}}
            response = client.post(f"{base}/{kind}", headers=owner.headers, json=body)
            assert response.status_code == 201, response.text

        def advance(kind, revision=1, headers=None):
            return client.patch(
                f"{base}/{kind}/{kind}-1/advance",
                headers=headers or owner.headers,
                json={"revision": revision},
            )

        for kind in ("projects", "requirements", "development", "tests", "deliveries"):
            create(kind)
        assert advance("projects").status_code == 200
        assert advance("development").status_code == 422
        assert advance("tests").status_code == 422
        for kind in ("development", "tests"):
            row, = client.get(f"{base}/{kind}", headers=owner.headers).json()["records"]
            assert (row["status"], row["revision"]) == ("planned", 1)
            assert advance(kind, headers=other.headers).status_code == 404
            assert advance(kind, headers=member.headers).status_code == 403
        assert advance("requirements").status_code == 200
        assert advance("development").json()["status"] == "in_progress"
        # Parallel testing is allowed, but verification requires reviewed development.
        assert advance("tests").json()["status"] == "executed"
        assert advance("tests", 2).status_code == 422
        assert advance("deliveries").status_code == 422
        assert advance("requirements", 2).status_code == 200
        assert advance("development", 2).json()["status"] == "reviewed"
        assert advance("tests", 2).json()["status"] == "verified"
        assert advance("deliveries").json()["status"] == "submitted"
        assert advance("deliveries", 2).json()["status"] == "accepted"
        assert advance("projects", 2).json()["status"] == "accepted"

    with client_for(mod) as restarted:
        for kind, expected in (("development", "reviewed"), ("tests", "verified"),
                               ("deliveries", "accepted"), ("projects", "accepted")):
            row, = restarted.get(f"{base}/{kind}", headers=owner.headers).json()["records"]
            assert (row["status"], row["revision"]) == (expected, 3)

def test_research_reviews_require_prior_evidence_and_record_final_actors(enterprise):
    from datetime import datetime, timedelta

    owner, other, member = enterprise
    mod = "research-technology-industry"
    base = f"/api/mod/{mod}/workspace"
    final_receipts = {}
    with client_for(mod) as client:
        entities = {e["id"]: e for e in client.get(base, headers=owner.headers).json()["entities"]}

        def create(actor, kind):
            response = client.post(
                f"{base}/{kind}", headers=actor.headers,
                json={"code": kind + "-1", "data": values_for(entities[kind])},
            )
            assert response.status_code == 201, response.text
            return response.json()

        def advance(actor, kind, revision):
            return client.patch(
                f"{base}/{kind}/{kind}-1/advance",
                headers=actor.headers, json={"revision": revision},
            )

        def read(actor, kind):
            response = client.get(f"{base}/{kind}", headers=actor.headers)
            assert response.status_code == 200, response.text
            row, = response.json()["records"]
            return row

        for actor in (owner, other):
            for kind in entities:
                create(actor, kind)
            assert advance(actor, "subjects", 1).status_code == 200

        # Other tenant's verified/accepted records share the same codes.
        for kind in ("experiments", "results", "knowledge_assets"):
            for revision in (1, 2):
                response = advance(other, kind, revision)
                assert response.status_code == 200, response.text

        original_result = read(owner, "results")
        original_asset = read(owner, "knowledge_assets")
        assert advance(owner, "results", 1).status_code == 422
        assert advance(owner, "knowledge_assets", 1).status_code == 422
        assert read(owner, "results") == original_result
        assert read(owner, "knowledge_assets") == original_asset
        assert advance(owner, "experiments", 1).status_code == 200
        assert advance(owner, "results", 1).status_code == 422
        assert read(owner, "results") == original_result
        assert advance(member, "experiments", 2).status_code == 403

        for kind in ("experiments", "results", "knowledge_assets"):
            if kind != "experiments":
                review = advance(owner, kind, 1)
                assert review.status_code == 200, review.text
                assert review.json()["status"] == "reviewed"
                assert "verification" not in review.json()
                if kind == "results":
                    assert advance(owner, "knowledge_assets", 1).status_code == 422
                    assert read(owner, "knowledge_assets") == original_asset
            response = advance(owner, kind, 2)
            assert response.status_code == 200, response.text
            row = response.json()
            assert row["status"] == entities[kind]["statuses"][-1]
            assert row["revision"] == 3
            receipt = row["verification"]
            assert receipt["verified_by"] == owner.user_id
            assert datetime.fromisoformat(receipt["verified_at"]).utcoffset() == timedelta(0)
            final_receipts[kind] = row
            assert advance(owner, kind, 2).status_code == 409
            assert read(owner, kind) == row
            assert read(other, kind)["verification"]["verified_by"] == other.user_id

    with client_for(mod) as reopened:
        for kind, expected in final_receipts.items():
            response = reopened.get(f"{base}/{kind}", headers=owner.headers)
            assert response.status_code == 200, response.text
            assert response.json()["records"] == [expected]
