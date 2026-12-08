"""Verify one approved desktop postcondition against the original scoped sales ledger."""

from __future__ import annotations

import time
from collections.abc import Callable

from app.domain.autonomy.computer_use_policy import desktop_readback_failure
from app.utils.operational_errors import RECOVERABLE_ERRORS


def sales_transition(verification: dict | None) -> dict | None:
    """Other verification shapes belong to their existing desktop or browser adapter."""
    if not isinstance(verification, dict) or "sales_order_state" not in verification:
        return None
    from app.db.models.sales import SALES_ORDER_STATE_FLOW

    condition = verification["sales_order_state"]
    if (
        set(verification) != {"sales_order_state"}
        or not isinstance(condition, dict)
        or set(condition) != {"order_id", "from", "to"}
        or type(condition["order_id"]) is not int
        or not 1 <= condition["order_id"] <= 2**63 - 1
        or condition["from"] not in SALES_ORDER_STATE_FLOW
        or condition["to"] not in SALES_ORDER_STATE_FLOW
        or condition["from"] == condition["to"]
    ):
        raise ValueError("Invalid sales order state transition")
    return condition


def read_order_state(condition: dict, context: dict) -> str | None:
    from sqlalchemy import select

    from app.application.agent_orchestrator.verification_transactions import sales_read_scope
    from app.db.models import SalesOrder

    try:
        with sales_read_scope(context, "query") as (db, tenant):
            return db.scalar(
                select(SalesOrder.state).where(
                    SalesOrder.tenant_id == tenant, SalesOrder.id == condition["order_id"]
                )
            )
    except (PermissionError,) + RECOVERABLE_ERRORS:
        return None


def finish_sales_readback(
    result: dict,
    condition: dict,
    context: dict,
    before_at: float,
    step_count: int,
    cancelled: Callable[[], bool],
) -> dict:
    failure = desktop_readback_failure(result, step_count)
    if failure is not None:
        return failure
    # A GUI may enqueue a commit. Poll only the original authorized row, never input.
    deadline = time.monotonic() + 2
    after = None
    while not cancelled():
        after = read_order_state(condition, context)
        remaining = deadline - time.monotonic()
        if after != condition["from"] or remaining <= 0:
            break
        time.sleep(min(0.15, remaining))
    matched = after == condition["to"]
    return {
        **result,
        "success": matched,
        "verified": matched,
        "status": "verified" if matched else "needs_verification",
        "verification": {
            "scope": "sales_order_state",
            "order_id": condition["order_id"],
            "before": condition["from"],
            "before_at": before_at,
            "after": after,
            "observed_at": time.time(),
            "business_state_verified": matched,
            # Other authorized writers may also update this order.
            "business_effect_verified": False,
        },
    }


def matches_live_state(condition: dict, observed: dict, context: dict, frozen_at: float) -> bool:
    return (
        observed.get("scope") == "sales_order_state"
        and type(observed.get("order_id")) is int
        and observed["order_id"] == condition["order_id"]
        and observed.get("before") == condition["from"]
        and observed.get("after") == condition["to"]
        and type(observed.get("before_at")) in {int, float}
        and type(observed.get("observed_at")) in {int, float}
        and frozen_at <= observed["before_at"] <= observed["observed_at"] <= time.time() + 5
        and read_order_state(condition, context) == condition["to"]
    )
