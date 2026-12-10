"""Advertising actual-spend review: preserve overrun evidence, bound final reviews."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    enterprise as enterprise,
    trusted_actor as trusted_actor,
    values_for,
)

MOD = "advertising-creative-industry"


@pytest.mark.parametrize(
    "first,second,budget,expected",
    [
        ("60", "60", "100", 422),
        ("60", "40", "100", 200),
        ("0.1", "0.2", "0.3", 200),
        ("100", "1e-35", "100", 422),
        ("0", "101", "100", 422),
        ("60", "60", "100", None),
    ],
)
def test_advertising_review_spend_within_placement_commitment(
    enterprise, first, second, budget, expected
):
    owner, other, member = enterprise
    base = f"/api/mod/{MOD}/workspace"
    with client_for(MOD) as client:
        entities = {
            e["id"]: e
            for e in client.get(base, headers=owner.headers).json()["entities"]
        }

        def create(headers, kind, code, **changes):
            response = client.post(
                f"{base}/{kind}",
                headers=headers,
                json={"code": code, "data": {**values_for(entities[kind]), **changes}},
            )
            assert response.status_code == 201, response.text

        def advance(headers, kind, code, revision):
            return client.patch(
                f"{base}/{kind}/{code}/advance",
                headers=headers,
                json={"revision": revision},
            )

        def seed(headers, prefix):
            customer, plan, asset, placement = (
                prefix + "-" + name for name in ("client", "plan", "asset", "placement")
            )
            create(headers, "clients", customer)
            assert advance(headers, "clients", customer, 1).status_code == 200
            create(headers, "plans", plan, client_id=customer, budget=budget)
            for revision in (1, 2):
                assert advance(headers, "plans", plan, revision).status_code == 200
            create(headers, "assets", asset, plan_id=plan)
            for revision in (1, 2):
                assert advance(headers, "assets", asset, revision).status_code == 200
            create(
                headers, "placements", placement,
                plan_id=plan, asset_id=asset, planned_spend=budget,
            )
            return placement

        def report(headers, placement, code, spend):
            create(
                headers, "performance", code,
                placement_id=placement, spend=spend, report_ref=code + "-receipt",
            )

        placement = seed(owner.headers, "a")
        report(owner.headers, placement, "first", first)
        report(owner.headers, placement, "second", second)
        # Collected actuals remain intact even when not authorized for final review.
        assert advance(owner.headers, "performance", "first", 1).status_code == 422
        for revision in (1, 2):
            assert advance(owner.headers, "placements", placement, revision).status_code == 200
        for code in ("first", "second"):
            assert advance(owner.headers, "performance", code, 1).status_code == 200
        assert advance(member.headers, "performance", "first", 2).status_code == 403
        assert advance(other.headers, "performance", "first", 2).status_code == 404

        if expected is None:
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(
                    lambda code: advance(owner.headers, "performance", code, 2),
                    ("first", "second"),
                ))
            assert sorted(response.status_code for response in responses) == [200, 422]
        else:
            responses = [
                advance(owner.headers, "performance", "first", 2),
                advance(owner.headers, "performance", "second", 2),
            ]
            assert [response.status_code for response in responses] == [200, expected]
        receipts = {
            response.json()["code"]: response.json()["verification"]
            for response in responses if response.status_code == 200
        }
        for code, receipt in receipts.items():
            assert receipt["verified_by"] == owner.user_id
            assert receipt["verified_at"]
            assert advance(owner.headers, "performance", code, 2).status_code == 409

        # Independent placements and tenants retain their own full commitments.
        for headers, prefix, code in (
            (owner.headers, "b", "independent"),
            (other.headers, "a", "first"),
        ):
            separate = seed(headers, prefix)
            for revision in (1, 2):
                assert advance(headers, "placements", separate, revision).status_code == 200
            report(headers, separate, code, budget)
            for revision in (1, 2):
                assert advance(headers, "performance", code, revision).status_code == 200

    with client_for(MOD) as restarted:
        rows = {
            row["code"]: row for row in restarted.get(
                f"{base}/performance", headers=owner.headers
            ).json()["records"]
        }
        for code, spend in (("first", first), ("second", second)):
            row = rows[code]
            assert Decimal(row["data"]["spend"]) == Decimal(spend)
            if code in receipts:
                assert (row["status"], row["revision"]) == ("reviewed", 3)
                assert row["verification"] == receipts[code]
            else:
                assert (row["status"], row["revision"]) == ("reconciled", 2)
                assert not row.get("verification")
        other_rows = restarted.get(
            f"{base}/performance", headers=other.headers
        ).json()["records"]
        assert len(other_rows) == 1
        assert Decimal(other_rows[0]["data"]["spend"]) == Decimal(budget)
