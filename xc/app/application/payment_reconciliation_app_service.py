"""Application facade for FHD model-payment reconciliation snapshots."""

from __future__ import annotations

from datetime import datetime
from typing import Any


def parse_period_dt(value: str) -> datetime | None:
    from app.domain.shared_services.fhd_payment_reconciliation import _parse_dt

    return _parse_dt(value)


def compute_fhd_period_snapshot(
    start: datetime, end: datetime, *, include_activity: bool = False
) -> dict[str, Any]:
    from app.domain.shared_services.fhd_payment_reconciliation import (
        compute_fhd_period_snapshot as impl,
    )

    if include_activity:
        from app.infrastructure.payment.payment_sot import model_payment_backend

        if model_payment_backend() != "json":
            raise ValueError("宿主独立支付订单来源不可用")
    return impl(
        start, end, include_activity=include_activity, require_settled_source=include_activity
    )


__all__ = ["compute_fhd_period_snapshot", "parse_period_dt"]
