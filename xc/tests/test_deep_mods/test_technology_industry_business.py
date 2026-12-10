"""Domain-only candidate checks. No production readiness or installation claim."""
import json
from pathlib import Path

import pytest

from app.mod_sdk.industry_business_contract import advance, metrics, validate_record

ROOT = Path(__file__).resolve().parents[2]
IDS = ["software-information-industry","ai-data-industry","internet-platform-industry","telecom-infrastructure-industry","culture-media-industry","advertising-creative-industry","research-technology-industry"]


def load(mod):
    return json.loads((ROOT / "mods" / "industry" / mod / "config" / "business.json").read_text(encoding="utf-8"))


def resolver(rows):
    return lambda entity, ident: rows.get((entity, ident))


@pytest.mark.parametrize("mod", IDS)
def test_contract_identity_and_real_field_validation(mod):
    doc = load(mod)
    assert doc["mod_id"] == mod
    assert doc["delivery_status"] == "workspace_candidate"
    catalog = json.loads((ROOT / "config" / "industry_presets.json").read_text(encoding="utf-8"))
    assert doc["industry_id"] in {row["id"] for row in catalog["company_industry_catalog"]["options"]}
    names = {row["id"] for row in doc["entities"]}
    assert len(names) == len(doc["entities"]) >= 4
    for entity in doc["entities"]:
        rows, payload = {}, {}
        assert len(set(entity["statuses"])) == len(entity["statuses"]) >= 3
        for field in entity["fields"]:
            key, kind = field["key"], field["type"]
            assert key not in payload
            if kind == "reference":
                assert field["target"] in names
                payload[key] = key + "-1"
                rows[(field["target"], payload[key])] = {"id": payload[key], "status": "registered"}
            elif kind == "date":
                payload[key] = "2026-12-08"
            elif kind == "decimal":
                payload[key] = "1"
            elif kind == "enum":
                payload[key] = field["choices"][0]
            else:
                payload[key] = "evidence-1"
        assert validate_record(doc, entity["id"], payload, resolver(rows)) == payload
        with pytest.raises(ValueError):
            validate_record(doc, entity["id"], {**payload, "tenant_id": "forged"}, resolver(rows))
        with pytest.raises(ValueError):
            advance(doc, entity["id"], payload, entity["statuses"][0], entity["statuses"][-1], resolver(rows))
        for key in payload:
            invalid = dict(payload)
            invalid.pop(key)
            with pytest.raises(ValueError):
                validate_record(doc, entity["id"], invalid, resolver(rows))


def test_software_failed_test_cannot_be_verified():
    doc = load("software-information-industry")
    payload = dict(development_id="dev1", case_id="case1", outcome="fail", evidence_ref="sha1")
    resolve = resolver({("development", "dev1"): {"id": "dev1", "status": "reviewed"}})
    with pytest.raises(ValueError):
        advance(doc, "tests", payload, "executed", "verified", resolve)
    assert advance(doc, "tests", {**payload, "outcome": "pass"}, "executed", "verified", resolve)["status"] == "verified"


def test_model_cost_uses_exact_decimal_and_completed_job():
    doc = load("ai-data-industry")
    payload = dict(job_id="job1", measured_units="2.5", unit_rate="0.4", billing_receipt="bill1")
    rows = {("jobs", "job1"): {"id": "job1", "status": "running", "usage": "2.50"}}
    resolve = resolver(rows)
    assert metrics(doc, "costs", payload, resolve)["amount"] == "1.00"
    extended = {**payload, "measured_units": "12345678901234567890", "unit_rate": "12345678901234567890"}
    assert metrics(doc, "costs", extended, resolve)["amount"] == "152415787532388367501905199875019052100"
    with pytest.raises(ValueError):
        advance(doc, "costs", payload, "draft", "reconciled", resolve)
    rows[("jobs", "job1")]["status"] = "completed"
    assert advance(doc, "costs", payload, "draft", "reconciled", resolve)["status"] == "reconciled"


def test_internet_restricted_user_cannot_publish():
    doc = load("internet-platform-industry")
    payload = dict(author_id="user1", title="article", content_ref="doc1", review_ref="review1")
    with pytest.raises(ValueError):
        advance(doc, "contents", payload, "reviewed", "published", resolver({
            ("platform_users", "user1"): {"id": "user1", "status": "restricted"},
        }))


def test_telecom_maintenance_requires_resolved_ticket():
    doc = load("telecom-infrastructure-industry")
    payload = dict(ticket_id="ticket1", scheduled_on="2026-12-08", inspection_ref="i1", verification_ref="v1")
    with pytest.raises(ValueError):
        advance(doc, "maintenance", payload, "performed", "verified", resolver({
            ("tickets", "ticket1"): {"id": "ticket1", "status": "assigned"},
        }))


def test_distribution_requires_same_content_and_valid_rights():
    doc = load("culture-media-industry")
    payload = dict(production_id="p1", right_id="r1", channel="channel", release_on="2026-12-08", delivery_ref="receipt")
    rows = {
        ("productions", "p1"): {"id": "p1", "status": "approved", "content_id": "c1"},
        ("rights", "r1"): {"id": "r1", "status": "verified", "content_id": "c2", "valid_from": "2026-12-01", "valid_to": "2026-12-31"},
    }
    resolve = resolver(rows)
    with pytest.raises(ValueError):
        advance(doc, "distribution", payload, "planned", "ready", resolve)
    rows[("rights", "r1")]["content_id"] = "c1"
    with pytest.raises(ValueError):
        advance(doc, "distribution", {**payload, "release_on": "2027-01-01"}, "planned", "ready", resolve)
    assert advance(doc, "distribution", payload, "planned", "ready", resolve)["status"] == "ready"


def test_advertising_budget_and_asset_must_match_plan():
    doc = load("advertising-creative-industry")
    payload = dict(asset_id="a1", plan_id="p1", channel="channel", planned_spend="101", external_receipt="receipt")
    resolve = resolver({
        ("assets", "a1"): {"id": "a1", "status": "approved", "plan_id": "p1"},
        ("plans", "p1"): {"id": "p1", "status": "approved", "budget": "100"},
    })
    with pytest.raises(ValueError):
        advance(doc, "placements", payload, "planned", "approved", resolve)
    assert advance(doc, "placements", {**payload, "planned_spend": "100"}, "planned", "approved", resolve)["status"] == "approved"


def test_research_result_requires_verified_experiment():
    doc = load("research-technology-industry")
    payload = dict(experiment_id="e1", title="result", evidence_ref="ev1", review_ref="review")
    with pytest.raises(ValueError):
        advance(doc, "results", payload, "reviewed", "accepted", resolver({
            ("experiments", "e1"): {"id": "e1", "status": "executed"},
        }))


@pytest.mark.parametrize("status", ["draft", "reconciled"])
@pytest.mark.parametrize("usage", ["2.4", "2.6", None])
def test_ai_cost_cannot_reconcile_or_review_mismatched_usage(status, usage):
    doc = load("ai-data-industry")
    payload = dict(job_id="job1", measured_units="2.5", unit_rate="0.4", billing_receipt="bill1")
    resolve = resolver({("jobs", "job1"): {"id": "job1", "status": "completed", "usage": usage}})
    target = "reconciled" if status == "draft" else "reviewed"
    with pytest.raises(ValueError):
        advance(doc, "costs", payload, status, target, resolve)


@pytest.mark.parametrize("units,usage", [("2.5", "2.50"), ("0.00", "0"), ("1e3", "1000")])
def test_ai_cost_accepts_numerically_equal_usage_and_preserves_precision(units, usage):
    doc = load("ai-data-industry")
    payload = dict(job_id="job1", measured_units=units, unit_rate="0.4", billing_receipt="bill1")
    resolve = resolver({("jobs", "job1"): {"id": "job1", "status": "completed", "usage": usage}})
    assert advance(doc, "costs", payload, "draft", "reconciled", resolve)["status"] == "reconciled"
    assert advance(doc, "costs", payload, "reconciled", "reviewed", resolve)["status"] == "reviewed"
    entity = next(row for row in doc["entities"] if row["id"] == "costs")
    assert entity["record_verification_at"] == "reviewed"
