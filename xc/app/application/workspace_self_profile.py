"""Read the primary XiaoC's self profile from the current host authorities."""

from __future__ import annotations

import time
from typing import Any

from app import build_identity
from app.application.capability_catalog import capability_entries
from app.application.neuro_learning import recall_replanning_experiences
from app.application.tenant_workspace_prefs import (
    WorkspacePrefsScopeConflict,
    _host_verified_autonomy_level,
    workspace_life_identity,
)
from app.infrastructure.auth.agent_mod_scope import _bound_actor
from app.infrastructure.billing.model_usage import (
    get_model_wallet,
    model_usage_database_path,
    model_usage_ledger_path,
    model_usage_wallet_backend,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS


def _unknown(reason: str) -> dict:
    return {"status": "unknown", "reason": reason}


def _deployment() -> dict:
    try:
        return {"status": "observed", **build_identity.verified_autonomy_deployment_binding()}
    except RECOVERABLE_ERRORS:
        return _unknown("verified_deployment_receipt_unavailable")


def _account_wallet(owner: str) -> dict:
    backend = model_usage_wallet_backend()
    if backend != "local":
        return {**_unknown("local_wallet_is_not_active_backend"), "backend": backend}
    try:
        if not (model_usage_database_path().is_file() or model_usage_ledger_path().is_file()):
            return _unknown("local_wallet_not_configured")
        wallet = get_model_wallet(owner)
    except RECOVERABLE_ERRORS:
        return _unknown("wallet_read_unavailable")
    if wallet.get("configured") is not True or wallet.get("user_id") != owner:
        return _unknown("local_wallet_not_configured")
    return {
        "status": "observed",
        "source": "local_model_wallet",
        "user_id": owner,
        "balance_units": wallet["balance_units"],
    }


def _account_history(owner: str, tenant: str, mod: str, actions: list[str]) -> dict:
    try:
        samples = recall_replanning_experiences(
            user_id=owner,
            tenant_id=tenant,
            mod_id=mod,
            allowed_actions=actions,
            limit=3,
            deadline=time.monotonic() + 2.0,
        )
    except RECOVERABLE_ERRORS:
        return _unknown("replanning_readback_unavailable")
    if not samples:
        return _unknown("no_verified_replanning_observations")
    return {
        "status": "observed",
        "source": "verified_replanning_sql_readback",
        "scope": {"user_id": owner, "tenant_id": tenant, "mod_id": mod},
        "observations": samples,
    }


def workspace_self_profile(context: dict[str, Any], *, expected_identity: dict | None) -> dict:
    actor = _bound_actor(context)
    grant = context["_actor_authorization"]
    try:
        identity = workspace_life_identity(actor.id)
    except ValueError:
        identity = None
    if identity != expected_identity:
        raise WorkspacePrefsScopeConflict("workspace_life_identity_changed")
    if identity is None:
        reason = "life_identity_unavailable"
    elif str(identity["tenant_id"] or "") != grant["execution_tenant_id"]:
        raise WorkspacePrefsScopeConflict("workspace_execution_tenant_changed")
    elif (
        identity["owner_user_id"] != actor.id
        or grant["market_authorization"]["impersonating_owner_id"] is not None
    ):
        reason = "original_owner_scope_required"
    else:
        reason = ""
    if reason:
        _bound_actor(context)
        if identity is not None and workspace_life_identity(actor.id) != identity:
            raise WorkspacePrefsScopeConflict("workspace_life_identity_changed")
        return {
            "identity": {"status": "observed", **identity} if identity else _unknown(reason),
            **{
                key: _unknown(reason)
                for key in ("deployment", "capabilities", "growth", "resources")
            },
        }
    owner, tenant, mod = str(actor.id), grant["execution_tenant_id"], grant["mod_id"]
    actions = sorted(entry["capability_id"] for entry in capability_entries(context))
    deployment = _deployment()
    level = _host_verified_autonomy_level(identity) if deployment["status"] == "observed" else None
    backend = model_usage_wallet_backend()
    profile = {
        "identity": {"status": "observed", **identity},
        "deployment": deployment,
        "capabilities": {
            "status": "observed" if actions else "unknown",
            "source": "ToolActionSpecV2",
            "mod_id": mod,
            "capability_ids": actions,
        },
        "growth": {
            "account_planning_history": _account_history(owner, tenant, mod, actions),
            "life_growth_history": _unknown("no_life_and_deployment_bound_growth_record"),
            "certified_autonomy": (
                {"status": "observed", "level": level}
                if level is not None
                else _unknown("independent_certification_unavailable")
            ),
        },
        "resources": {
            "account_model_wallet": _account_wallet(owner),
            "task_budget": _unknown("no_original_task_selected"),
            "compute_capacity": _unknown("no_life_bound_capacity_receipt"),
        },
    }
    # Revalidate the subject and permissions after reading the separate authorities.
    _bound_actor(context)
    if (
        workspace_life_identity(actor.id) != identity
        or _deployment() != deployment
        or model_usage_wallet_backend() != backend
        or (level is not None and _host_verified_autonomy_level(identity) != level)
        or sorted(entry["capability_id"] for entry in capability_entries(context)) != actions
    ):
        raise WorkspacePrefsScopeConflict("workspace_self_profile_scope_changed")
    return profile
