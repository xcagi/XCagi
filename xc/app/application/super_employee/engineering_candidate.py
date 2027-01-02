"""Verify only the original management role's deterministic, effect-free proposals."""

from __future__ import annotations

import hashlib

_TASK = {"workspace_id", "task"}
_PATCH = _TASK | {"allowed_paths", "patch"}
_DRAFT = _PATCH | {"ticket_id"}
_REVISION = {"prior_run_id", "expected_head_sha", "expected_pr_number"}
_INPUTS = {
    "prepare_development_task": _TASK,
    "prepare_development_candidate": _PATCH,
    "prepare_draft_pr_candidate": _DRAFT,
    "prepare_draft_pr_revision": _DRAFT | _REVISION,
    "prepare_issue_close_candidate": _TASK | {"ticket_id", "expected_issue_number"},
}


def engineering_candidate_action(employee_id, payload):
    """Only single-ticket proposals are eligible to skip upstream collaboration."""
    return proposal_action(employee_id, payload) and "ticket_id" in payload["architecture"]


def proposal_action(employee_id, payload):
    if (employee_id != "top-architect" or not isinstance(payload, dict)
            or set(payload) != {"action", "architecture"} or not isinstance(payload["action"], str)):
        return False
    data = payload["architecture"]
    return (isinstance(data, dict) and set(data) == _INPUTS.get(payload["action"])
            and ("ticket_id" not in data or type(data["ticket_id"]) is int and 0 < data["ticket_id"] < 2**63))


def verified_candidate(params, output):
    from app.application.admin_control.solution_reception import _direct_readonly_fact

    payload = params.get("input")
    if not proposal_action(params.get("employee_id"), payload):
        return None
    fact = _direct_readonly_fact(params, output)
    if not fact or fact.get("status") != "awaiting_host_approval":
        return None
    architecture = payload["architecture"]
    request = fact.get("engineering_request")
    if not isinstance(request, dict) or set(request) != {"tool_id", "action", "params"}:
        return None
    if (request["tool_id"], request["action"]) != ("super_employee", "develop"):
        return None
    if not isinstance(architecture.get("task"), str):
        return None
    expected = {**architecture, "task": architecture["task"].strip()}
    if payload["action"] == "prepare_issue_close_candidate":
        expected["operation"] = "close_issue"
    else:
        draft = "ticket_id" in expected
        expected.update(operation="change", publish=draft, open_pr=draft)
        if payload["action"] == "prepare_draft_pr_revision":
            expected["revision"] = {key: expected.pop(key) for key in _REVISION}
        if "patch" in expected and (
            not isinstance(expected["patch"], str)
            or fact.get("allowed_paths") != expected.pop("allowed_paths")
            or fact.get("patch_sha256") != hashlib.sha256(expected["patch"].encode()).hexdigest()
        ):
            return None
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    return expected if canonical_digest(request["params"]) == canonical_digest(expected) else None


def local_engineering_plan(run, saved, payload, call):
    """An existing tool grant is mandatory, even for the original approved work order."""
    import xcagi_core

    from app.application.employee_runtime.agent import restore_xiaox_employee_gate
    from app.application.employee_runtime.task_continuity import task_admission_origin
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    plan = run.metadata.get("plan") or {}
    workspace = (call.metadata.get("verification_contract") or {}).get("workspace_sha256")
    if not (workspace and run.steps and saved.get("_employee_gate_contract")
            and saved.get("workspace_root") and saved["workspace_root"] == saved.get("workspace_path")
            and task_admission_origin({}, saved["workspace_root"])["workspace_sha256"] == workspace
            and xcagi_core.employee_continuity_bound(run, saved, ("top-architect", workspace, canonical_digest))
            and xcagi_core.employee_plan_matches(payload.get("steps"), plan.get("nodes"), run.steps)):
        return False
    actions, check = restore_xiaox_employee_gate("top-architect", saved)
    if actions != saved.get("employee_tool_allowlist") or "super_employee.develop" not in actions:
        return False
    project = run.steps[0].params.get("workspace_id")
    return bool(project and all(
        (s.tool_id, s.action) == ("super_employee", "develop") and s.params.get("workspace_id") == project
        and local_development(s.params) and check(s.tool_id, s.action, dict(s.params)).get("ok") is True
        for s in run.steps
    ))


def local_development(params):
    """Neither delegate the edit to the host CLI nor publish from the native employee."""
    return bool(
        params.get("publish") is False and params.get("open_pr", False) is False
        and set(params) <= {"workspace_id", "operation", "task", "patch", "publish", "open_pr"}
        and (params.get("operation") == "verify" and "patch" not in params
             or params.get("operation") == "change" and isinstance(params.get("patch"), str)
             and params["patch"].strip())
    )


def native_engineering_run(child, saved):
    from xcagi_core import NATIVE_TRANSPORT

    from app.application.employee_runtime.agent import restore_xiaox_employee_gate

    meta = child.metadata
    if not (child.intent == "xiaox.runtime" and meta.get("runtime_transport") == NATIVE_TRANSPORT
            and saved.get("employee_id") == "top-architect" and saved.get("source") == "employee_runtime"
            and saved.get("_employee_gate_contract") and not meta.get("runtime_native_workspace")
            and meta.get("runtime_gate_required") is True and meta.get("runtime_employee_catalogue_bound") is True
            and meta.get("runtime_allowed_actions") == ["super_employee.develop"]):
        return False
    actions, _ = restore_xiaox_employee_gate("top-architect", saved, input_data=meta.get("_xiaox_input_data"))
    return actions == meta["runtime_allowed_actions"]


def architect_patch_scope(params, root):
    """Check Git's own path interpretation. The workflow gate sees the patch only as one string."""
    import subprocess
    from pathlib import Path

    from app.application.employee_runtime.loader import load_employee_pack_from_disk, parse_employee_config_v2
    from app.application.employee_runtime.workspace_guard import build_employee_gate
    from app.application.super_employee.engineering import _git

    if not local_development(params):
        return False
    if "patch" not in params:
        return True
    try:
        manifest = load_employee_pack_from_disk("top-architect")["manifest"]
        gate = build_employee_gate("top-architect", manifest, parse_employee_config_v2(manifest), root)
        stats = _git(Path(root), "apply", "--numstat", "-z", "-", input_text=params["patch"])
        if not gate or not stats.endswith("\0"):
            return False
        for item in stats[:-1].split("\0"):
            added, removed, path = item.split("\t", 2)
            if not (added.isdecimal() and removed.isdecimal() and path and path.strip() == path
                    and gate("super_employee", {"output_path": path}).get("ok") is True):
                return False
        return True
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False


def architect_usage(child):
    """Reconcile only this verified native run. A settled model call proves no subscription or authorship."""
    import json
    import sqlite3
    from contextlib import closing

    import xcagi_core

    from app.application.agent_orchestrator.task_models import usage_scope_of_run
    from app.infrastructure.billing.model_usage_ledger import model_usage_database_path

    unknown = {"status": "unknown", "codex_subscription": "unknown", "authorship": "unknown"}
    try:
        runtime = child.metadata.get("xiaox_runtime") or {}
        calls = runtime.get("model_requests") or {}
        scope = usage_scope_of_run(child)
        route = child.metadata.get("runtime_route_identity")
        if (not route or not xcagi_core.model_routes_match(child.metadata, [route]) or not calls or not child.user_id or not scope["task_id"] or scope["tenant_id"]
                or scope["employee_id"] != "top-architect" or xcagi_core.model_unsettled(runtime)):
            return unknown
        totals = {}
        uri = model_usage_database_path().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            outstanding = {f"xiaox:{child.run_id}:{r}": (r, c) for r, c in calls.items()}
            rows = db.execute("SELECT usage_key, state, payload FROM entries WHERE run_id = ?", (child.run_id,))
            for key, state, raw in rows:
                entry = json.loads(raw)
                if entry["entry_type"] != "model_call":
                    continue
                request_id, call = outstanding.pop(key)
                if state != "complete":
                    return unknown
                meta = entry["metadata"]
                usage = call["usage"]
                market = call["gateway_kind"] == "market"
                settled = (meta["platform_receipt"]["usage"] if market else meta["settlement_usage"])
                if (not request_id or call["route_identity"] != route
                        or market and (entry["billing_source"] != "platform_xcagi" or
                                       meta["platform_receipt"]["request_id"] != request_id)
                        or call["gateway_kind"] not in {"responses", "market", "litellm"}
                        or call["gateway_kind"] != "responses" and call.get("gateway_attempts_verified") is not True
                        or type(entry["cost_units"]) is not int or entry["cost_units"] < 0
                        or call["state"] not in {"completed", "failed"} or call["usage_key"] != key
                        or entry["usage_key"] != key or entry["run_id"] != child.run_id
                        or entry["user_id"] != child.user_id or entry["source"] != "xiaox.model_gateway"
                        or meta["usage_status"] != "settled" or entry["billing_status"] not in {"debited", "metered", "unmetered"}
                        or meta["usage_scope"] != scope or entry["cost_units"] != call["cost_units"]
                        or not call["model"] or not call["provider_id"]
                        or any(entry[k] != call[k] for k in ("model", "provider_id"))
                        or not xcagi_core.valid_model_usage(usage) or settled != usage
                        or any(entry[k] != usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens"))):
                    return unknown
                kind = call["purpose"]
                if call["state"] == "failed":
                    kind = "failed"
                elif (call["model_identity_verified"] is not True or not call["expected_response_model"]
                      or call["observed_model"] != call["expected_response_model"]):
                    return unknown
                elif call.get("inventory_job_id"):
                    kind = "inventory"
                elif kind not in {"execution", "verification"}:
                    return unknown
                bucket = totals.setdefault(kind, {"calls": 0, "tokens": 0, "cost_units": 0})
                bucket["calls"] += 1
                bucket["tokens"] += usage["total_tokens"]
                bucket["cost_units"] += entry["cost_units"]
            if outstanding:
                return unknown
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, AttributeError):
        return unknown
    return {**unknown, "status": "settled" if "execution" in totals else "unknown", "breakdown": totals}
