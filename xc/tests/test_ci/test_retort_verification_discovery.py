import io
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest
import yaml

from scripts.autonomy.prepare_retort_verification import prepare


@pytest.fixture
def run(tmp_path):
    env = {
        "PARA_GITHUB_REQUEST_ID": "00000000-0000-0000-0000-000000000001",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "42",
        "GITHUB_REPOSITORY": "xcagi/XCagi",
        "GITHUB_SHA": "a" * 40,
        "MODSTORE_PARA_DISPATCH_TOKEN": "test-only",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
    }
    state = {
        "request_id": env["PARA_GITHUB_REQUEST_ID"],
        "run_id": 42,
        "repository": env["GITHUB_REPOSITORY"],
        "finished": True,
        "conclusion": "success",
    }
    return env, state


def read(state):
    return lambda *args, **kwargs: io.BytesIO(json.dumps(state).encode())


def test_ordinary_verified_request_needs_no_external_checkout(run, tmp_path):
    env, state = run
    prepare(env, read(state), stage="discover")
    assert (tmp_path / "output").read_text() == "retort=false\n"
    assert not (tmp_path / "retort-request.json").exists()

    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load((root / ".github/workflows/fhd-para-github-worker.yml").read_text())
    steps = workflow["jobs"]["independent-verification"]["steps"]
    (discover,) = (s for s in steps if s.get("id") == "request")
    (checkout,) = (s for s in steps if s.get("with", {}).get("path") == "verifier")
    (verify,) = (s for s in steps if s.get("id") == "protocol")
    assert steps.index(checkout) < steps.index(discover) < steps.index(verify)
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    assert verify["if"] == "steps.request.outputs.retort == 'true'"
    assert verify["working-directory"] == "verifier"
    assert "pip install ./xc/packages/retort_engine" in verify["run"]
    assert not any(s.get("with", {}).get("repository") == "xcagi/XCMAX" for s in steps)
    (candidate,) = (s for s in steps if s.get("with", {}).get("path") == "after")
    assert steps.index(verify) < steps.index(candidate)
    assert "--stage discover" in discover["run"]
    assert "--stage verify" in verify["run"]


def test_wrong_management_run_cannot_skip_verification(run, tmp_path):
    env, state = run
    state["run_id"] += 1
    with pytest.raises(ValueError, match="unconfirmed employee execution"):
        prepare(env, read(state), stage="discover")
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("digest_matches", [True, False])
def test_frozen_request_validated_before_exposing_target_or_image(
    run, tmp_path, monkeypatch, digest_matches
):
    env, state = run
    image = "registry/image@sha256:" + "b" * 64
    protocol = {
        "request_id": state["request_id"],
        "repository": state["repository"],
        "source_sha": env["GITHUB_SHA"],
        "container_image": image,
        "protocol_digest": "digest-from-verifier",
    }
    target = "c" * 40
    state.update(benchmark_protocol=protocol, target_sha=target, internal_note="unrelated")
    prepare(env, read(state), stage="discover")
    assert (tmp_path / "output").read_text() == "retort=true\n"
    receipt = json.loads((tmp_path / "retort-request.json").read_text())
    assert receipt == {"benchmark_protocol": protocol, "target_sha": target}

    contract = ModuleType("retort_engine.evolution_contract")
    contract.digest = Mock(return_value=protocol["protocol_digest"] if digest_matches else "other")
    monkeypatch.setitem(sys.modules, contract.__name__, contract)
    env["GITHUB_OUTPUT"] = str(tmp_path / "verified-output")
    if digest_matches:
        prepare(env, stage="verify")
        assert (tmp_path / "verified-output").read_text().splitlines() == [
            "retort=true",
            f"target_sha={target}",
            f"image={image}",
        ]
        assert json.loads((tmp_path / "retort-protocol.json").read_text()) == protocol
    else:
        with pytest.raises(ValueError, match="frozen protocol"):
            prepare(env, stage="verify")
        assert (tmp_path / "verified-output").read_text() == ""
        assert not (tmp_path / "retort-protocol.json").exists()
    contract.digest.assert_called_once_with(
        {k: v for k, v in protocol.items() if k != "protocol_digest"}
    )
