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

    return impl(start, end, include_activity=True) if include_activity else impl(start, end)


__all__ = ["compute_fhd_period_snapshot", "parse_period_dt"]
