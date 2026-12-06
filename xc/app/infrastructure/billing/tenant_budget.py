"""Explicit tenant limits for new, attributed runtime commitments in the usage ledger."""

from __future__ import annotations

import json

from app.infrastructure.billing import model_usage as ledger


class TenantBudgetExceeded(RuntimeError):
    """The requested maximum exceeds the enterprise's remaining authorized units."""


class BudgetRevisionConflict(ValueError):
    """Another authorized policy revision already changed the budget."""


def _enabled_schema(db):
    return db.execute("PRAGMA user_version").fetchone()[0] == 2


def _install(db):
    if _enabled_schema(db):
        return
    db.execute(
        """CREATE TABLE tenant_budget_revisions (
            tenant TEXT NOT NULL, revision INTEGER NOT NULL, ceiling INTEGER,
            actor TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (tenant, revision))"""
    )
    db.execute(
        """CREATE TABLE tenant_budget_admissions (
            usage_key TEXT PRIMARY KEY, tenant TEXT NOT NULL, revision INTEGER NOT NULL,
            identity TEXT NOT NULL, ceiling INTEGER NOT NULL, units INTEGER NOT NULL,
            status TEXT NOT NULL)"""
    )
    db.execute("CREATE INDEX budget_admissions_tenant ON tenant_budget_admissions(tenant)")
    # Older versions must not reopen this database and admit work outside an approved limit.
    db.execute("PRAGMA user_version=2")


def _policy(db, tenant):
    if not _enabled_schema(db):
        return None
    return db.execute(
        "SELECT revision, ceiling, actor, created_at FROM tenant_budget_revisions "
        "WHERE tenant=? ORDER BY revision DESC LIMIT 1",
        (tenant,),
    ).fetchone()


def _snapshot(db, tenant):
    policy = _policy(db, tenant)
    rows = (
        dict(
            db.execute(
                "SELECT status, sum(units) FROM tenant_budget_admissions WHERE tenant=? GROUP BY status",
                (tenant,),
            )
        )
        if policy
        else {}
    )
    ceiling = policy[1] if policy else None
    held = rows.get("reserved", 0)
    spent = rows.get("settled", 0)
    return {
        "tenant_id": tenant,
        "limit_units": ceiling,
        "revision": policy[0] if policy else 0,
        "authorized_by": policy[2] if policy else None,
        "authorized_at": policy[3] if policy else None,
        "reserved_units": held,
        "settled_units": spent,
        "available_units": None if ceiling is None else max(0, ceiling - held - spent),
    }


def read_budget(tenant):
    with ledger._usage_db() as db:
        snapshot = _snapshot(db, tenant)
        revisions = []
        if snapshot["revision"]:
            revisions = [
                {
                    "revision": revision,
                    "limit_units": limit,
                    "authorized_by": actor,
                    "authorized_at": at,
                }
                for revision, limit, actor, at in db.execute(
                    "SELECT revision,ceiling,actor,created_at FROM tenant_budget_revisions "
                    "WHERE tenant=? ORDER BY revision DESC LIMIT 100",
                    (tenant,),
                )
            ]
        return {**snapshot, "recent_revisions": revisions}


def configure_budget(tenant, actor, ceiling, expected_revision):
    if (
        not tenant
        or not actor
        or (ceiling is not None and (type(ceiling) is not int or not 0 <= ceiling < 2**63))
    ):
        raise ValueError("A tenant, owner and valid explicit cost-unit limit are required")
    if type(expected_revision) is not int or not 0 <= expected_revision < 2**63 - 1:
        raise ValueError("A valid budget revision is required")
    with ledger._usage_db(write=True) as db:
        policy = _policy(db, tenant)
        if policy and policy[:3] == (expected_revision + 1, ceiling, actor):
            return _snapshot(db, tenant)
        if (policy[0] if policy else 0) != expected_revision:
            raise BudgetRevisionConflict("企业预算已变更，请读取最新版本")
        _install(db)
        db.execute(
            "INSERT INTO tenant_budget_revisions VALUES (?,?,?,?,?)",
            (tenant, expected_revision + 1, ceiling, actor, ledger._utc_iso()),
        )
        return _snapshot(db, tenant)


def _identity(scope, run_id, user_id, provider_id, model, kind):
    return json.dumps([scope, run_id, user_id, provider_id, model, kind], sort_keys=True)


def reserve(db, *, key, scope, run_id, user_id, provider_id, model, kind, units):
    tenant = (scope or {}).get("tenant_id")
    if not tenant or not _enabled_schema(db):
        return
    identity = _identity(scope, run_id, user_id, provider_id, model, kind)
    existing = db.execute(
        "SELECT identity, ceiling FROM tenant_budget_admissions WHERE usage_key=?", (key,)
    ).fetchone()
    if existing:
        if existing != (identity, units):
            raise ValueError("企业预算预留与原始请求不一致")
        return
    policy = _policy(db, tenant)
    if not policy or policy[1] is None:
        return
    if type(units) is not int or units < 0:
        raise ValueError("无效的预算预留金额")
    snapshot = _snapshot(db, tenant)
    if units > snapshot["available_units"]:
        raise TenantBudgetExceeded("本次预留超出企业已核准的剩余用量")
    db.execute(
        "INSERT INTO tenant_budget_admissions VALUES (?,?,?,?,?,?,?)",
        (key, tenant, policy[0], identity, units, units, "reserved"),
    )


def reserve_market_model(*, key, scope, run_id, user_id, provider_id, model, token_ceiling):
    if not (scope or {}).get("tenant_id"):
        return
    with ledger._usage_db(write=True) as db:
        reserve(
            db,
            key=key,
            scope=scope,
            run_id=run_id,
            user_id=user_id,
            provider_id=provider_id,
            model=model,
            kind="platform_settlement",
            units=ledger.estimate_llm_cost_units(total_tokens=token_ceiling),
        )


def _entry_authority(entry):
    if (
        entry.get("source") == "agent_orchestrator.tool_call"
        and entry.get("entry_type") == "tool_call"
    ):
        return "tool_call"
    if entry.get("source") == "xiaox.model_gateway" and entry.get("entry_type") == "model_call":
        if (
            entry.get("wallet_backend") == "audit"
            and entry.get("billing_source") == "platform_xcagi"
        ):
            return "platform_settlement"
        if "reservation_units" in (entry.get("metadata") or {}):
            return "model_call"
    return None


def reserve_entry(db, entry):
    metadata = entry.get("metadata") or {}
    if not (
        (
            entry.get("source") == "xiaox.model_gateway"
            and metadata.get("usage_status") == "reserved"
        )
        or (
            entry.get("source") == "agent_orchestrator.tool_call"
            and entry.get("tool_status") == "pre_execution"
        )
    ):
        return
    reserve(
        db,
        key=entry["usage_key"],
        scope=metadata.get("usage_scope"),
        run_id=entry["run_id"],
        user_id=entry["user_id"],
        provider_id=entry["provider_id"],
        model=entry["model"],
        kind=entry["entry_type"],
        units=entry["cost_units"],
    )


def apply_receipt(db, entry, state):
    if not _enabled_schema(db):
        return
    key = entry.get("usage_key")
    row = db.execute(
        "SELECT identity, ceiling FROM tenant_budget_admissions WHERE usage_key=?", (key,)
    ).fetchone()
    if not row:
        return
    meta = entry.get("metadata") or {}
    if row[0] != _identity(
        meta.get("usage_scope"),
        entry["run_id"],
        entry["user_id"],
        entry["provider_id"],
        entry["model"],
        _entry_authority(entry),
    ):
        raise ValueError("企业预算回执与原始归属不一致")
    if state != "complete" or meta.get("usage_status") == "settlement_pending":
        return
    billing = entry.get("billing_status")
    refund = (entry.get("refund") or {}).get("status")
    if billing in {"insufficient_balance", "market_debit_failed"} or refund in {
        "refunded",
        "audit_only",
        "not_required",
        "not_charged",
    }:
        units = 0
    elif billing in {"debited", "unmetered", "metered"} and meta.get("usage_status") != "reserved":
        units = entry["cost_units"]
    else:
        return
    if type(units) is not int or not 0 <= units <= row[1]:
        raise ValueError("企业用量超过原授权")
    db.execute(
        "UPDATE tenant_budget_admissions SET units=?, status='settled' WHERE usage_key=?",
        (units, key),
    )
