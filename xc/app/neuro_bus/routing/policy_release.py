"""Build-reviewed routing releases. Runtime storage can request a grant but cannot issue one."""

from __future__ import annotations

from typing import Any

from app.infrastructure.neuro_learning import digest

# Release engineering pins the digest of the independently reviewed request in
# the product build. No key or grant is delegated to the learner or the tenant.
REVIEWED_RELEASE_SHA256: frozenset[str] = frozenset()
ROLLOUT_RATIO = {"canary": 0.05, "full": 1.0}


def release_request(scope: str, candidate: dict[str, Any], stage: str) -> str | None:
    """Identify exactly one proposed cohort, artifact, frozen baseline and evidence."""
    if (
        stage not in ROLLOUT_RATIO
        or candidate.get("scope") != scope
        or candidate.get("purpose") != "routing"
        or candidate.get("lineage_status") != "VALID"
        or candidate.get("stage") not in ("shadow", "canary", "full")
        or candidate.get("status") not in ("candidate", "active")
        or type(candidate.get("baseline_success_rate")) not in (int, float)
        or not 0 <= candidate["baseline_success_rate"] <= 1
        or (stage == "full" and not candidate.get("canary_evaluation"))
    ):
        return None
    fields = (
        "scope",
        "purpose",
        "version",
        "sha256",
        "model_spec",
        "experiment",
        "source_manifest",
        "evaluation_source_manifest",
        "training_task_ids",
        "training_sample_ids",
        "holdout",
        "shadow",
    )
    if not all(candidate.get(key) for key in fields):
        return None
    evidence = {key: candidate[key] for key in (*fields, "baseline_success_rate")}
    if stage == "full":
        evidence["canary_evaluation"] = candidate["canary_evaluation"]
    return digest(["xcagi.reviewed-routing-release.v1", stage, ROLLOUT_RATIO[stage], evidence])


def reviewed_release(scope: str, candidate: dict[str, Any], stage: str) -> bool:
    return (
        bool(REVIEWED_RELEASE_SHA256)
        and release_request(scope, candidate, stage) in REVIEWED_RELEASE_SHA256
    )
