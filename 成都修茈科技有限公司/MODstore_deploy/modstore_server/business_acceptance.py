"""Project separately signed work-order gate events into the V3 closeout contract."""
import json
import os
import re
from datetime import UTC, datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from modstore_server.customer_delivery_receipts import canonical_sha256

GATE = "business_acceptance_v3"
_FIELDS = {
    "source": "source_kind synthetic",
    "approval": "approved_by approved_action_sha256",
    "execution": "executed_by approved_action_sha256",
    "database": "inventory_committed finance_committed readback_verified inventory_readback_sha256 finance_readback_sha256",
    "artifact": "format download_hash_verified artifact_sha256",
    "independent_reconciliation": "reconciliation_sha256 original_to_database database_to_artifact inventory_and_accounting approval_scope verifier_id",
    "customer_confirmation": "artifact_sha256 confirmed_by confirmed_at",
}
_ACTOR = {"approval": "approved_by", "execution": "executed_by",
          "independent_reconciliation": "verifier_id", "customer_confirmation": "confirmed_by"}
_DUTY = "receipt_id actor_id duty grant_id tool_call_id authorization result action_sha256 valid_from performed_at valid_until stage_sha256"


def _require(condition):
    if not condition:
        raise ValueError("unverified business receipt")


def _fields(row, fixed, extra):
    _require(isinstance(row, dict) and set(row) == set(fixed).union(extra.split()))
    for k, v in row.items():
        if k in fixed:
            _require(type(v) is type(fixed[k]) and v == fixed[k])
        elif k.endswith("_sha256"):
            _require(re.fullmatch("[0-9a-f]{64}", v))
        elif k == "synthetic":
            _require(v is False)
        elif k in ("inventory_committed", "finance_committed", "readback_verified", "download_hash_verified",
                   "original_to_database", "database_to_artifact", "inventory_and_accounting", "approval_scope"):
            _require(v is True)
        else:
            _require(isinstance(v, str) and v.strip() == v and 0 < len(v) <= 192)


def _host_run(run, identity, approval, execution):
    _require(set(run) == set(identity) | {"status", "metadata", "tool_calls"})
    _fields({k: run[k] for k in identity}, identity, "")
    _require(run["status"] == "completed" and set(run["metadata"]) == {"approval_receipt"})
    grant = run["metadata"]["approval_receipt"]
    _fields(grant, {"approved_by": approval["actor_id"], "grant_id": approval["grant_id"],
                    "params_sha256": execution["params_sha256"]}, "step_id tool_id action")
    call, = run["tool_calls"]
    _require(set(call) == {"call_id", "status", "metadata", "step_id", "tool_id", "action"}
             and call["status"] == "completed" and call["call_id"] == execution["tool_call_id"]
             and call["metadata"] == {"verification": {"accepted": True}}
             and call["metadata"]["verification"]["accepted"] is True
             and all(call[k] == grant[k] for k in ("step_id", "tool_id", "action")))


def _project(view, incoming):
    history, context = view["history"], view["context"]
    index = max(i for i, e in enumerate(history) if e["event"] == "transition" and e["to"] == "released")
    release = history[index]["ref"]
    identity = {k: context[k] for k in ("tenant_id", "customer_id", "task_id")}
    identity.update(issue_number=view["issue_number"], version=release["release_version"],
                    build_sha=release["build_sha"], run_id=release["run_id"])
    _require(context.get("business_acceptance_required") is True
             and view["status"] in ("released", "verifying", "closed")
             and identity["version"] == view["release_version"] and identity["issue_number"] > 0
             and re.fullmatch("[a-f0-9]{40}", identity["build_sha"])
             and all(type(v) in (int, str) and str(v or "").strip() for v in identity.values()))
    _require(all(e["ref"].get("run_id") != identity["run_id"] for e in history[:index]
                 if e["event"] == "transition" and e["to"] == "released"))
    links = [e["ref"]["issue_number"] for e in history if e["event"] in ("transition", "github_linked") and "issue_number" in e["ref"]]
    _require(links and all(type(n) is int and n == identity["issue_number"] for n in links))
    events = [e["ref"] for e in history[index+1:] if e["event"] == "gate" and e["ref"].get("gate") == GATE]
    _require(all(e["gate_status"] == "verified" for e in events))
    proofs = [e["evidence"] for e in events]
    if incoming is not None:
        _require(view["status"] != "closed")
        proofs.append(incoming)
    _require(0 < len(proofs) <= len(_FIELDS) and (incoming is not None or len(proofs) == len(_FIELDS)))
    registry = json.loads(os.environ.get("MODSTORE_BUSINESS_PUBLIC_KEYS_JSON", "{}"))
    keys = registry[str(identity["tenant_id"])][str(identity["customer_id"])]
    stages, duties, seen, actors, used = {}, {}, set(), set(), set()
    host_run = None
    now, previous = datetime.now(UTC), datetime.min.replace(tzinfo=UTC)
    for role, proof in zip(_FIELDS, proofs):
        expected = {"stage", "signature"}
        if role in ("approval", "execution", "independent_reconciliation"):
            expected.add("duty")
        if role == "execution":
            expected.add("host_run")
        _require(set(proof) == expected)
        stage = proof["stage"]
        status = "accepted" if role == "customer_confirmation" else "verified"
        _fields(stage, dict(identity, status=status), "receipt_id source_sha256 " + _FIELDS[role])
        _require(stage["receipt_id"] not in seen)
        seen.add(stage["receipt_id"])
        actor = stage[_ACTOR[role]] if role in _ACTOR else role
        public = bytes.fromhex(keys[role][actor])
        _require(public not in used and actor not in actors)
        used.add(public)
        actors.add(actor)
        signed = ["business-stage/v3", view["wo_id"], role, {k: proof[k] for k in expected - {"signature"}}]
        Ed25519PublicKey.from_public_bytes(public).verify(
            bytes.fromhex(proof["signature"]), bytes.fromhex(canonical_sha256(signed)))
        stages[role] = stage
        _require(stages["source"]["source_kind"] == "authorized_customer_original"
                 and stage["source_sha256"] == stages["source"]["source_sha256"])
        if "duty" in proof:
            duty = duties[role] = proof["duty"]
            _fields(duty, identity, _DUTY + (" params_sha256" if role == "execution" else ""))
            _require(duty["authorization"] == "granted" and duty["result"] == "succeeded"
                     and duty["actor_id"] == actor and duty["duty"] == role
                     and duty["receipt_id"] == stage["receipt_id"]
                     and duty["stage_sha256"] == canonical_sha256(stage)
                     and duty["action_sha256"] == stages["approval"]["approved_action_sha256"]
                     and stage.get("approved_action_sha256", duty["action_sha256"]) == duty["action_sha256"])
            for field in ("grant_id", "tool_call_id"):
                _require(duty[field] not in seen)
                seen.add(duty[field])
            start, time, end = (datetime.fromisoformat(duty[k]) for k in ("valid_from", "performed_at", "valid_until"))
            _require(start <= time < end and previous <= time <= now)
            previous = time
        if role == "execution":
            host_run = proof["host_run"]
            _host_run(host_run, identity, duties["approval"], duties["execution"])
            _require(previous < datetime.fromisoformat(duties["approval"]["valid_until"]))
        if role == "artifact":
            _require(stage["format"] == "xlsx")
        if role == "customer_confirmation":
            _require(stage["artifact_sha256"] == stages["artifact"]["artifact_sha256"]
                     and previous <= datetime.fromisoformat(stage["confirmed_at"]) <= now)
    if incoming is not None:
        return True
    return dict(identity, status="accepted", stages=stages, duty_receipts=duties, host_run=host_run,
                source_sha256=stages["source"]["source_sha256"], artifact_sha256=stages["artifact"]["artifact_sha256"])


def project(view, incoming=None):
    try:
        return _project(view, incoming)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, InvalidSignature):
        return None
