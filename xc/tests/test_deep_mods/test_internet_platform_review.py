"""Internet platform review gates through the installed, tenant-scoped workspace."""

from datetime import datetime

import pytest

from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    enterprise as enterprise,
    values_for,
)

MOD = "internet-platform-industry"
BASE = f"/api/mod/{MOD}/workspace"


@pytest.mark.parametrize("entity,reference", [("transactions", "buyer_id"), ("contents", "author_id")])
def test_restriction_between_review_stages_preserves_records(enterprise, entity, reference):
    owner, other, member = enterprise
    with client_for(MOD) as client:
        config = client.get(BASE, headers=owner.headers)
        assert config.status_code == 200
        entities = {item["id"]: item for item in config.json()["entities"]}

        def create(kind, code, **overrides):
            data = {**values_for(entities[kind]), **overrides}
            response = client.post(
                f"{BASE}/{kind}", headers=owner.headers, json={"code": code, "data": data}
            )
            assert response.status_code == 201, response.text

        def advance(kind, code, revision, headers=owner.headers):
            return client.patch(
                f"{BASE}/{kind}/{code}/advance", headers=headers, json={"revision": revision}
            )

        for code in ("restricted-user", "active-user"):
            create("platform_users", code)
            assert advance("platform_users", code, 1).status_code == 200
        for code, user in (("blocked", "restricted-user"), ("allowed", "active-user")):
            create(entity, code, **{reference: user})
            response = advance(entity, code, 1)
            assert response.status_code == 200, response.text
            if entity == "contents":
                receipt = response.json()["verification"]
                assert str(receipt["verified_by"]) == str(owner.user_id)
                assert datetime.fromisoformat(receipt["verified_at"]).tzinfo is not None
            else:
                assert "verification" not in response.json()

        assert advance("platform_users", "restricted-user", 2).status_code == 200
        assert advance(entity, "blocked", 2).status_code == 422
        assert advance(entity, "allowed", 2, other.headers).status_code == 404
        assert advance(entity, "allowed", 2, member.headers).status_code == 403
        accepted = advance(entity, "allowed", 2)
        assert accepted.status_code == 200, accepted.text
        receipt = accepted.json()["verification"]
        assert str(receipt["verified_by"]) == str(owner.user_id)
        assert datetime.fromisoformat(receipt["verified_at"]).tzinfo is not None
        assert advance(entity, "allowed", 2).status_code == 409

    with client_for(MOD) as reopened:
        response = reopened.get(f"{BASE}/{entity}", headers=owner.headers)
        assert response.status_code == 200
        rows = {row["code"]: row for row in response.json()["records"]}
        assert rows["blocked"]["revision"] == 2
        assert rows["blocked"]["status"] == entities[entity]["statuses"][1]
        assert rows["allowed"]["revision"] == 3
        assert rows["allowed"]["verification"] == receipt
        assert reopened.get(f"{BASE}/{entity}", headers=other.headers).json()["records"] == []
