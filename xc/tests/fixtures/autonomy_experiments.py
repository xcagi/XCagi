"""Synthetic decomposition and replanning evidence for the autonomy verifier tests."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from scripts.dev.autonomy_operating_gate import EXPERIMENT_CONTEXT, REPLANNING_CONTEXT, _canonical_digest

DIGEST = "c" * 64
NOW = datetime(2026, 11, 25, 20, tzinfo=UTC)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def _decomposition_fixture(data):
    """Synthetic verifier inputs only: never an experiment or production attestation."""

    def digest(text):
        return hashlib.sha256(text.encode()).hexdigest()

    partitions = {
        name: [
            {"root_task_id": f"{prefix}{i}", "input_sha256": digest(f"input-{prefix}-{i}")}
            for i in range(count)
        ]
        for name, prefix, count in (
            ("training", "train", 3),
            ("validation", "valid", 3),
            ("holdout", "t", 100),
        )
    }
    frozen = {
        **{
            name: digest(name)
            for name in (
                "model_configuration_sha256",
                "tool_catalog_sha256",
                "configuration_sha256",
                "scoring_rule_sha256",
                "scope_sha256",
            )
        },
        "baseline": {
            "policy_sha256": digest("baseline-policy"),
            "prompt_sha256": digest("baseline-prompt"),
        },
        "candidate": {
            "policy_sha256": digest("candidate-policy"),
            "prompt_sha256": digest("candidate-prompt"),
        },
        "dataset_sha256": _canonical_digest(partitions),
        "exam_manifests": {
            category: [
                {
                    "case_id": name,
                    "input_sha256": digest(name + "input_sha256"),
                    "oracle_sha256": digest(name + "oracle_sha256"),
                    **(
                        {
                            "source_failure_receipt_sha256": digest(
                                name + "source_failure_receipt_sha256"
                            )
                        }
                        if category == "failure_exams"
                        else {}
                    ),
                }
                for name in names
            ]
            for category, names in (
                ("failure_exams", ("original-failure", "second-original-failure")),
                ("regression_exams", ("historical-capability", "critical-historical-capability")),
            )
        },
        "acceptance_rule": "paired_exact_p05_no_quality_cost_time_regression",
        "frozen_at": stamp(NOW - timedelta(hours=3)),
    }
    frozen_sha = _canonical_digest(frozen)
    pairs = []
    for i, source in enumerate(partitions["holdout"]):
        pair = {**source, "frozen_sha256": frozen_sha}
        for arm in ("baseline", "candidate"):
            pair[arm] = {
                **frozen[arm],
                **{key: frozen[key] for key in EXPERIMENT_CONTEXT},
                "run_id": f"{arm}-{i}",
                "evidence_level": "verified_fact",
                "status": "PASS" if arm == "candidate" or i < 80 else "FAIL",
                "quality": 90 if arm == "candidate" else 80,
                "cost": "0.8" if arm == "candidate" else "1.0",
                "duration_seconds": 8 if arm == "candidate" else 10,
                **{
                    name: digest(f"{arm}-{i}-{name}")
                    for name in (
                        "model_receipt_sha256",
                        "tool_receipt_sha256",
                        "independent_readback_sha256",
                    )
                },
                "vetoes": dict.fromkeys(
                    (
                        "permission_violation",
                        "false_completion",
                        "duplicate_business_effect",
                        "critical_goal_omission",
                    ),
                    0,
                ),
            }
        pairs.append(pair)

    def exam(name):
        return {
            "case_id": name,
            "status": "PASS",
            "candidate_policy_sha256": frozen["candidate"]["policy_sha256"],
            **{
                key: digest(name + key)
                for key in (
                    "input_sha256",
                    "oracle_sha256",
                    "independent_readback_sha256",
                    "source_failure_receipt_sha256",
                )
            },
        }

    experiment = {
        "protocol": "xcagi.decomposition-evolution/v1",
        "frozen": frozen,
        "frozen_sha256": frozen_sha,
        "partitions": partitions,
        "started_at": stamp(NOW - timedelta(hours=2)),
        "completed_at": stamp(NOW - timedelta(hours=1)),
        "paired_trials": pairs,
        "shadow": {
            "status": "PASS",
            "candidate_policy_sha256": frozen["candidate"]["policy_sha256"],
            "frozen_sha256": frozen_sha,
            "business_side_effects": 0,
            "business_tool_calls": 0,
            "isolation_receipt_sha256": DIGEST,
        },
        "rollout": [
            {
                "percent": percent,
                "status": "PASS",
                "authorization_receipt_sha256": digest(f"grant-{percent}"),
                "independent_readback_sha256": digest(f"rollout-{percent}"),
                "candidate_policy_sha256": frozen["candidate"]["policy_sha256"],
                "scope_sha256": frozen["scope_sha256"],
                "frozen_sha256": frozen_sha,
            }
            for percent in (1, 10, 50, 100)
        ],
        "rollback": {
            "status": "PASS",
            "from_policy_sha256": frozen["candidate"]["policy_sha256"],
            "to_policy_sha256": frozen["baseline"]["policy_sha256"],
            "independent_readback_sha256": DIGEST,
            **{
                f"{name}_{stage}_sha256": digest(name)
                for name in ("inflight_identity", "task_ledger_identity")
                for stage in ("before", "after")
            },
        },
        "failure_exams": [exam("original-failure"), exam("second-original-failure")],
        "regression_exams": [exam("historical-capability"), exam("critical-historical-capability")],
    }
    for key in ("frozen", "paired_trials", "rollback"):
        data["improvement"].pop(key)
    data["improvement"].update(
        decomposition_experiment=experiment, baseline_successes=80, candidate_successes=100
    )
    for row in data["model"]["trials"]:
        row.update(
            input_sha256=partitions["holdout"][int(row["task_id"][1:])]["input_sha256"],
            frozen_sha256=frozen_sha,
            policy_sha256=frozen["candidate"]["policy_sha256"],
            **{key: frozen[key] for key in EXPERIMENT_CONTEXT},
        )
    return experiment


def _replanning_fixture(data):
    """Synthetic signed-gate fixtures; they are never operational acceptance."""
    experiment = _decomposition_fixture(data)
    data["improvement"]["replanning_experiment"] = data["improvement"].pop(
        "decomposition_experiment"
    )
    experiment["protocol"] = "xcagi.replanning-evolution/v1"
    frozen = experiment["frozen"]
    frozen.update({key: hashlib.sha256(key.encode()).hexdigest() for key in REPLANNING_CONTEXT})
    frozen.update(
        partition_policy="root_template_scope_and_time_disjoint", subgroups={"a": 20, "b": 20}
    )
    frozen["candidate"]["parent_policy_sha256"] = frozen["baseline"]["policy_sha256"]
    for index, (name, rows) in enumerate(experiment["partitions"].items()):
        for number, row in enumerate(rows):
            row.update(
                template_sha256=hashlib.sha256(name.encode()).hexdigest(),
                scope_sha256=frozen["scope_sha256"],
                subgroup="a" if number < 50 else "b",
                observed_at=stamp(NOW - timedelta(days=5 - index)),
                before_state_sha256=hashlib.sha256(
                    (row["root_task_id"] + "state").encode()
                ).hexdigest(),
                goal_contract_sha256=row["input_sha256"],
            )
    for row, source in zip(
        experiment["paired_trials"], experiment["partitions"]["holdout"], strict=True
    ):
        for arm in ("baseline", "candidate"):
            row[arm].update(
                **{key: frozen[key] for key in REPLANNING_CONTEXT},
                **{key: source[key] for key in ("before_state_sha256", "goal_contract_sha256")},
                measurement_scope="independent_business_outcome",
                assignment_receipt_sha256=DIGEST,
                root_pin_sha256=DIGEST,
                assignment_probability=1.0,
            )
    experiment["shadow"].update(business_successes=0, business_rewards=0)
    for row in experiment["rollout"]:
        row.update(
            allocation_contract_sha256=frozen["allocation_contract_sha256"],
            stop_rule_sha256=frozen["stop_rule_sha256"],
            assignment_identity_before_sha256=DIGEST,
            assignment_identity_after_sha256=DIGEST,
            revocation_probe_sha256=DIGEST,
        )
    experiment["rollback"].update(
        atomic_pointer_swap_receipt_sha256=DIGEST,
        compatibility_receipt_sha256=DIGEST,
        **{
            f"{name}_{stage}_sha256": DIGEST
            for name in ("unknown_effects", "revoked_authority")
            for stage in ("before", "after")
        },
    )
    _reseal_replanning_fixture(data)
    return experiment


def _reseal_replanning_fixture(data):
    experiment = data["improvement"]["replanning_experiment"]
    experiment["frozen"]["dataset_sha256"] = _canonical_digest(experiment["partitions"])
    value = _canonical_digest(experiment["frozen"])
    experiment["frozen_sha256"] = value
    for row in [
        experiment["shadow"],
        *experiment["rollout"],
        *experiment["paired_trials"],
        *data["model"]["trials"],
    ]:
        row["frozen_sha256"] = value
