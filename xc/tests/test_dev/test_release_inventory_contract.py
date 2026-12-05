from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/dev"))
import product_lines_status
from product_lines_status import release_inventory_errors


def catalog():
    return json.loads((ROOT / "config/download_release.json").read_text())


def delivery():
    return {
        "product": "xcagi",
        "sku": "enterprise",
        "platform": "macos",
        "arch": "arm64",
        "channel": "stable-ota",
        "source_sha": "a" * 40,
        "build_run_id": "123",
        "artifact_sha256": "b" * 64,
        "state": "published",
        "signature": "signed",
        "notarization": "accepted",
        "evidence": {
            "acceptance": "acceptance.json",
            "authorization": "approval.json",
            "publication": "readback.json",
        },
    }


def test_preserved_history_is_one_catalog():
    data = catalog()
    assert not release_inventory_errors(data)
    versions = [row["version"] for row in data["release_history"]]
    assert len(versions) == len(set(versions))
    assert "1.0.0.4" in versions and "1.0.0.6" in versions
    fourth = next(row for row in data["release_history"] if row["version"] == "1.0.0.4")
    assert fourth["publication_state"] == "unknown"
    assert fourth["provenance"]["path"] == "xc/CHANGELOG.md"
    assert "太阳鸟" in json.dumps(data["release_history"], ensure_ascii=False)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda row: row.pop("artifact_sha256"),
        lambda row: row.update(source_sha="short"),
        lambda row: row.update(state="ready"),
        lambda row: row["evidence"].pop("acceptance"),
        lambda row: row["evidence"].pop("authorization"),
        lambda row: row["evidence"].pop("publication"),
        lambda row: row.update(signature="unsigned"),
        lambda row: row.update(notarization="unknown"),
        lambda row: row.update(state="withdrawn"),
    ],
)
def test_artifact_publication_fails_closed_without_identity_and_evidence(mutation):
    data, record = catalog(), delivery()
    data["release_history"][0]["deliveries"] = [record]
    assert not release_inventory_errors(data)
    mutation(record)
    assert release_inventory_errors(data)


def test_aliases_and_duplicate_artifacts_do_not_create_extra_generations():
    data = catalog()
    data["release_history"][0]["aliases"] = [data["release_history"][1]["version"]]
    assert release_inventory_errors(data)
    data = catalog()
    data["release_history"][0]["deliveries"] = [delivery(), copy.deepcopy(delivery())]
    assert release_inventory_errors(data)

def test_product_line_workflows_match_repository_and_reject_inactive_inputs(monkeypatch):
    cfg = product_lines_status.load_config()
    desktop = next(line for line in cfg["lines"] if line["id"] == "desktop-erp")
    active = ".github/workflows/engineering-checks.yml"
    missing = ".github/workflows/removed-release.yml"
    nested = "xc/.github/workflows/release-desktop.yml"
    desktop["workflows"] = [active, missing, nested]
    monkeypatch.setattr(product_lines_status, "load_config", lambda: cfg)

    status = product_lines_status.build_status()
    projected = next(line for line in status["lines"] if line["id"] == "desktop-erp")
    assert projected["workflows"] == [active]
    assert {
        item["source"] for item in status["drift"]
        if item["id"] == "product-line-workflow" and item["level"] == "error"
    } == {missing, nested}


def test_current_product_lines_publish_owned_workflow_sources():
    status = product_lines_status.build_status()
    assert not [item for item in status["drift"] if item["id"] == "product-line-workflow"]
    lines = {line["id"]: line for line in status["lines"]}
    assert ".github/workflows/fhd-windows-backend-runtime.yml" in lines["desktop-erp"]["workflows"]
    assert ".github/workflows/fhd-ci-mobile-flutter.yml" in lines["mobile-app"]["workflows"]
    assert lines["ai-store"]["workflows"] == []
    rendered = product_lines_status.render_doc(status)
    assert "XCAGI 三产品线状态" in rendered
    assert lines["ai-store"]["workflow_evidence_source"] in rendered
