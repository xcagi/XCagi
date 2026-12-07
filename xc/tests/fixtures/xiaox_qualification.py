"""Synthetic local evidence for protocol tests, never real-provider acceptance."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from app.infrastructure.xiaox.policy import (
    CODEX_VERSION,
    QUALIFICATION_CHECKS,
    ModelRoute,
    qualification_host_identity,
)


def synthetic_qualification(
    route: ModelRoute, directory: Path, *, checks: dict | None = None
) -> dict:
    binding = {
        "route_identity": route.identity,
        "codex_version": CODEX_VERSION,
        "host_identity": qualification_host_identity(),
        "checks": dict.fromkeys(QUALIFICATION_CHECKS, "PASS") if checks is None else dict(checks),
    }
    evidence = {
        "schema": "xcmax.runtime-qualification-evidence.v1",
        "ok": True,
        "test_fixture": "synthetic-not-live-acceptance",
        **binding,
    }
    path = directory / ("attempt-synthetic-" + uuid.uuid4().hex) / "evidence.json"
    path.parent.mkdir(parents=True)
    raw = json.dumps(evidence, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return {
        "schema": "xcmax.runtime-qualification.v1",
        "model_kind": "real",
        **binding,
        "evidence_refs": [str(path)],
        "evidence_sha256": {str(path): hashlib.sha256(raw).hexdigest()},
    }


def qualified_local_route(tmp_path: Path) -> tuple[ModelRoute, Path]:
    """Build the shared local model route and its corresponding test qualification file."""
    route = ModelRoute(
        base_url="http://127.0.0.1:19112/v1",
        model="test-fixture-model",
        provider_id="fixture",
        upstream_vendor="test-fixture",
        context_window=32000,
        max_output_tokens=4000,
    )
    # Synthetic receipt for contract tests, never evidence of real route qualification.
    qualification = tmp_path / "fixture-qualification.json"
    qualification.write_text(json.dumps(synthetic_qualification(route, qualification.parent)))
    return route, qualification
