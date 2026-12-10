"""Telecom installation, dispatch and maintenance admission regression."""
import json
from pathlib import Path

import pytest

from app.mod_sdk.industry_business_contract import advance
from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    enterprise as enterprise,
    trusted_actor as trusted_actor,
    values_for,
)

MOD = "telecom-infrastructure-industry"
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "entity,current,target,related,status,allowed",
    [
        ("devices", "registered", "installed", "network_resources", "retired", False),
        ("devices", "registered", "installed", "network_resources", "planned", True),
        ("devices", "registered", "installed", "network_resources", "available", True),
        ("devices", "installed", "operational", "network_resources", "planned", False),
        ("tickets", "open", "assigned", "devices", "registered", False),
        ("tickets", "open", "assigned", "devices", "installed", True),
        ("tickets", "open", "assigned", "devices", "operational", True),
        ("tickets", "assigned", "resolved", "devices", "installed", False),
        ("maintenance", "scheduled", "performed", "tickets", "open", False),
        ("maintenance", "scheduled", "performed", "tickets", "assigned", True),
        ("maintenance", "scheduled", "performed", "tickets", "resolved", True),
        ("maintenance", "performed", "verified", "tickets", "assigned", False),
        ("maintenance", "performed", "verified", "tickets", "resolved", True),
    ],
)
def test_telecom_admission(entity, current, target, related, status, allowed):
    contract = json.loads(
        (ROOT / "mods" / "industry" / MOD / "config" / "business.json").read_text(encoding="utf-8")
    )
    schema = next(item for item in contract["entities"] if item["id"] == entity)
    payload = values_for(schema)

    def resolve(kind, code):
        if kind == related and code == related + "-1":
            return {"id": code, "status": status}
        return None

    if allowed:
        assert advance(contract, entity, payload, current, target, resolve)["status"] == target
    else:
        with pytest.raises(ValueError, match="business prerequisite"):
            advance(contract, entity, payload, current, target, resolve)


def test_telecom_dispatch_and_verification_persist(enterprise):
    owner, other, member = enterprise
    base = f"/api/mod/{MOD}/workspace"
    with client_for(MOD) as client:
        entities = client.get(base, headers=owner.headers).json()["entities"]
        for entity in entities:
            kind = entity["id"]
            response = client.post(
                f"{base}/{kind}",
                headers=owner.headers,
                json={"code": kind + "-1", "data": values_for(entity)},
            )
            assert response.status_code == 201, response.text

        def step(kind, revision, headers=owner.headers):
            return client.patch(
                f"{base}/{kind}/{kind}-1/advance", headers=headers, json={"revision": revision}
            )

        assert step("tickets", 1).status_code == 422
        assert step("maintenance", 1).status_code == 422
        assert step("devices", 1).status_code == 200
        assert step("tickets", 1).status_code == 200
        assert step("tickets", 2).status_code == 422
        assert step("maintenance", 1).status_code == 200
        assert step("maintenance", 2).status_code == 422
        assert step("network_resources", 1).status_code == 200
        assert step("devices", 2).status_code == 200
        assert step("tickets", 2).status_code == 200
        assert step("maintenance", 2, member.headers).status_code == 403
        assert step("maintenance", 2, other.headers).status_code == 404
        result = step("maintenance", 2)
        assert result.status_code == 200, result.text
        receipt = result.json()["verification"]
        assert receipt["verified_by"] == owner.user_id
        assert receipt["verified_at"]
        assert step("maintenance", 2).status_code == 409

    with client_for(MOD) as restarted:
        rows = restarted.get(f"{base}/maintenance", headers=owner.headers).json()["records"]
        assert len(rows) == 1
        assert (rows[0]["status"], rows[0]["revision"]) == ("verified", 3)
        assert rows[0]["verification"] == receipt
        assert restarted.get(f"{base}/maintenance", headers=other.headers).json()["records"] == []
