import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
NIGHTLY = ROOT / ".github/workflows/nightly-release.yml"
PRODUCT = "2.1.0.3"
SOURCE = "c" * 40
STORE = {"marketing_version": "2.1.0", "build_number": "010"}


@pytest.mark.parametrize(
    ("mapping", "approved"),
    [
        (json.dumps({PRODUCT: STORE}), True),
        (json.dumps({"2.1.0.2": STORE}), False),
        ("", False),
        ("invalid", False),
        (json.dumps({PRODUCT: STORE}) * 2, False),
        (json.dumps({PRODUCT: {"marketing_version": "2.1.0"}}), False),
        (json.dumps({PRODUCT: {**STORE, "build_number": 10}}), False),
        (json.dumps({PRODUCT: {**STORE, "build_number": "10\n-f"}}), False),
        (json.dumps({PRODUCT: {**STORE, "marketing_version": PRODUCT}}), False),
    ],
)
@pytest.mark.parametrize("product", [PRODUCT, "1.0.0.9", "1.0.1.0"])
def test_nightly_dispatch_binds_approved_store_inputs_to_product(tmp_path, mapping, approved, product):
    mapping = mapping.replace(PRODUCT, product)
    workflow = yaml.safe_load(NIGHTLY.read_text())
    steps = workflow["jobs"]["release"]["steps"]
    dispatch = next(s for s in steps if s.get("name") == "Dispatch the verified product candidate")
    assert (
        "inputs.ios_candidate_versions || vars.NIGHTLY_IOS_CANDIDATE_VERSIONS"
        in (dispatch["env"]["APPROVED_IOS_VERSIONS"])
    )
    assert dispatch["env"]["SOURCE_SHA"] == "${{ steps.publish_candidate.outputs.source_sha }}"
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$ARGV_LOG"\n')
    gh.chmod(0o700)
    argv_log = tmp_path / "argv"
    summary = tmp_path / "summary"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "ARGV_LOG": str(argv_log),
        "GITHUB_STEP_SUMMARY": str(summary),
        "REPO": "example/test",
        "APPROVED_IOS_VERSIONS": mapping,
        "PRODUCT_VERSION": product,
        "SOURCE_SHA": SOURCE,
    }
    subprocess.run(["bash", "-c", dispatch["run"]], env=env, check=True)
    argv = argv_log.read_text().splitlines()
    assert argv[:7] == [
        "workflow",
        "run",
        "build-all-packages.yml",
        "--repo",
        "example/test",
        "--ref",
        "main",
    ]
    assert argv[7:13] == [
        "-f",
        f"version={product}",
        "-f",
        f"source_sha={SOURCE}",
        "-f",
        "ios_signing_mode=xcode-managed",
    ]
    if approved:
        assert argv[13:] == ["-f", "ios_marketing_version=2.1.0", "-f", "ios_build_number=010"]
        assert "BLOCKED" not in summary.read_text()
    else:
        assert argv[13:] == []
        assert "iOS BLOCKED" in summary.read_text()
