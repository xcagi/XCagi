"""Decode a persisted learning checkpoint before making it eligible for a lease."""

from __future__ import annotations

import json
import math
from typing import Any


class InvalidLearningCheckpoint(ValueError):
    """Persisted consumer state cannot safely be interpreted or replaced."""


def _references(rows: Any, *, legacy_window: bool = False) -> None:
    if not isinstance(rows, list):
        raise InvalidLearningCheckpoint("invalid checkpoint source collection")
    for row in rows:
        if not isinstance(row, dict):
            raise InvalidLearningCheckpoint("invalid checkpoint row")
        # Original observation windows could be checkpointed before event binding.
        # Keep those readable for the existing evidence revalidation, never promote
        # a trace ID to a source event or admit it in an artifact manifest.
        key = "trace_id" if legacy_window and "event_id" not in row else "event_id"
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise InvalidLearningCheckpoint("invalid checkpoint source reference")


def _identities(values: Any) -> None:
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise InvalidLearningCheckpoint("invalid checkpoint identities")


def _artifact(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise InvalidLearningCheckpoint("invalid checkpoint artifact")
    _references(value.get("source_manifest", []))
    _references(value.get("evaluation_source_manifest", []))
    for field in ("holdout", "shadow", "canary_evaluation"):
        nested = value.get(field, {})
        if not isinstance(nested, dict):
            raise InvalidLearningCheckpoint("invalid checkpoint evaluation")
        _references(nested.get("source_manifest", []))


def is_manifest_only_shadow(candidate: dict[str, Any]) -> bool:
    """Historical source-only snapshots must still participate in revocation."""
    return (
        candidate.keys() == {"version", "stage", "source_manifest"}
        and candidate["stage"] == "shadow"
        and isinstance(candidate["version"], str)
        and bool(candidate["version"].strip())
        and bool(candidate["source_manifest"])
    )


def load_checkpoint(raw: str) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise InvalidLearningCheckpoint("duplicate checkpoint field")
        return result

    def finite(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):
            raise InvalidLearningCheckpoint("nonfinite checkpoint value")
        return value

    try:
        state = json.loads(raw, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    except (ValueError, RecursionError) as exc:
        raise InvalidLearningCheckpoint("unreadable learning checkpoint") from exc
    if not isinstance(state, dict):
        raise InvalidLearningCheckpoint("object checkpoint required")
    for name in ("offset", "evaluation_offset"):
        value = state.get(name, 0)
        if type(value) is not int or not 0 <= value < 2**63:
            raise InvalidLearningCheckpoint("invalid checkpoint cursor")
    for name in ("last_observed", "lease_until"):
        value = state.get(name, 0)
        if type(value) not in (int, float) or not 0 <= value < 2**63:
            raise InvalidLearningCheckpoint("invalid checkpoint time")
    if not isinstance(state.get("lease_token", ""), str):
        raise InvalidLearningCheckpoint("invalid checkpoint lease")
    for name in (
        "window",
        "holdout",
        "shadow_window",
        "monitor_window",
        "replanning_window",
        "outcome_window",
    ):
        _references(state.get(name, []), legacy_window=name == "window")
    native = state.get("replanning_learning", {})
    candidate = state.get("candidate", {})
    if not isinstance(native, dict) or not isinstance(candidate, dict):
        raise InvalidLearningCheckpoint("invalid checkpoint policy")
    for key in ("active_policy", "previous_policy", "replanning_evolution"):
        _artifact(state.get(key))
    _artifact(candidate)
    _artifact(native.get("candidate"))
    _identities(native.get("trained_sample_ids", []))
    if native.get("candidate"):
        _identities(native["candidate"].get("training_sample_ids", []))
    if candidate and not isinstance(candidate.get("stage"), str):
        raise InvalidLearningCheckpoint("missing checkpoint stage")
    if candidate.get("stage") == "shadow" and not is_manifest_only_shadow(candidate):
        _identities(candidate.get("training_task_ids"))
        _identities(candidate.get("holdout", {}).get("task_ids"))
        sequence = candidate.get("created_sequence")
        if type(sequence) is not int or not 0 <= sequence < 2**63:
            raise InvalidLearningCheckpoint("invalid shadow sequence")
    return state
