"""Culture/media contract regression; external release is not performed."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.mod_sdk.industry_business_contract import advance
from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    enterprise,
    trusted_actor,
)

MOD = "culture-media-industry"
ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads(
    (ROOT / "mods" / "industry" / MOD / "config/business.json").read_text()
)


@pytest.mark.parametrize("status,allowed", [
    ("planned", False), ("created", True), ("reviewed", True),
    ("unknown", False), (None, False),
])
def test_production_requires_created_content(status, allowed):
    payload = dict(content_id="c", version="v1", master_ref="m", review_ref="r")
    def resolve(entity, code):
        if entity == "contents" and code == "c" and status is not None:
            return {"id": code, "status": status}
        return None
    if allowed:
        assert advance(CONTRACT, "productions", payload, "planned", "produced", resolve)["status"] == "produced"
    else:
        with pytest.raises(ValueError):
            advance(CONTRACT, "productions", payload, "planned", "produced", resolve)


@pytest.mark.parametrize("stage,target", [("planned", "ready"), ("ready", "released")])
@pytest.mark.parametrize("rights_status,content_id,release_on,allowed", [
    ("verified", "c", "2026-12-01", True),
    ("verified", "c", "2026-12-31", True),
    ("revoked", "c", "2026-12-10", False),
    ("verified", "different", "2026-12-10", False),
    ("verified", "c", "2027-01-01", False),
])
def test_distribution_rechecks_rights(stage, target, rights_status, content_id, release_on, allowed):
    rows = {
        ("productions", "p"): {"id": "p", "status": "approved", "content_id": "c"},
        ("rights", "r"): {"id": "r", "status": rights_status, "content_id": content_id,
                          "valid_from": "2026-12-01", "valid_to": "2026-12-31"},
    }
    payload = dict(production_id="p", right_id="r", channel="web",
                   release_on=release_on, delivery_ref="receipt")
    resolve = lambda entity, code: rows.get((entity, code))
    if allowed:
        assert advance(CONTRACT, "distribution", payload, stage, target, resolve)["status"] == target
    else:
        with pytest.raises(ValueError):
            advance(CONTRACT, "distribution", payload, stage, target, resolve)


def test_release_receipt_and_revoked_rights(enterprise):
    owner, other, member = enterprise
    base = f"/api/mod/{MOD}/workspace"
    with client_for(MOD) as client:
        def create(entity, code, **data):
            result = client.post(f"{base}/{entity}", headers=owner.headers,
                                 json={"code": code, "data": data})
            assert result.status_code == 201, result.text

        def step(entity, code, revision, headers=owner.headers):
            return client.patch(f"{base}/{entity}/{code}/advance", headers=headers,
                                json={"revision": revision})

        create("contents", "c", title="work", format="video", source_ref="source")
        create("productions", "p", content_id="c", version="v1", master_ref="master", review_ref="review")
        assert step("productions", "p", 1).status_code == 422
        assert step("contents", "c", 1).status_code == 200
        assert step("productions", "p", 1).json()["status"] == "produced"
        assert step("productions", "p", 2).status_code == 422
        assert step("contents", "c", 2).status_code == 200
        assert step("productions", "p", 2).json()["status"] == "approved"
        create("rights", "r", content_id="c", licensor_ref="licensor", valid_from="2026-12-01",
               valid_to="2026-12-31", license_ref="license")
        assert step("rights", "r", 1).status_code == 200
        for code in ("good", "blocked"):
            create("distribution", code, production_id="p", right_id="r", channel="web",
                   release_on="2026-12-10", delivery_ref=code)
            ready = step("distribution", code, 1)
            assert ready.status_code == 200, ready.text
            assert "verification" not in ready.json()
        assert step("distribution", "good", 2, member.headers).status_code == 403
        assert step("distribution", "good", 2, other.headers).status_code == 404
        released = step("distribution", "good", 2)
        assert released.status_code == 200, released.text
        receipt = released.json()["verification"]
        assert receipt["verified_by"] == owner.user_id
        assert datetime.fromisoformat(receipt["verified_at"]).utcoffset() == timezone.utc.utcoffset(None)
        assert step("distribution", "good", 2).status_code == 409
        assert step("rights", "r", 2).status_code == 200
        assert step("distribution", "blocked", 2).status_code == 422
    with client_for(MOD) as reopened:
        records = reopened.get(f"{base}/distribution", headers=owner.headers).json()["records"]
        rows = {row["code"]: row for row in records}
        assert rows["good"]["status"] == "released"
        assert rows["good"]["verification"] == receipt
        assert rows["blocked"]["status"] == "ready"
        assert "verification" not in rows["blocked"]
        assert reopened.get(f"{base}/distribution", headers=other.headers).json()["records"] == []
