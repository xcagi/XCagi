"""Keep the founder evidence projection on the host scalar contract."""

from __future__ import annotations

import pytest

from app.domain.app_pure import founder_autonomy_employee_summary, founder_autonomy_support
from app.utils.scalars import coerce_float


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 0.0),
        (False, 0.0),
        ("", 0.0),
        (0, 0.0),
        (True, 1.0),
        ("0.25", 0.25),
        (-1.5, -1.5),
        ("invalid", 0.0),
        ({}, 0.0),
        ([1], 0.0),
    ],
)
def test_founder_evidence_scalar_contract(value, expected):
    assert founder_autonomy_support._as_float is coerce_float
    assert founder_autonomy_employee_summary._as_float is coerce_float
    summary = founder_autonomy_employee_summary.build_employee_live_summary(
        {
            "assignment_ratio": value,
            "proof_ratio": value,
            "burn_in_proof_ratio": value,
            "production_proof_ratio": value,
            "production_window_hours": "24",
        },
        {"planned": "2", "proven_employees": 1, "production_workforce_ready": False},
    )
    for key in (
        "employee_assignment_ratio",
        "employee_proof_ratio",
        "employee_burn_in_proof_ratio",
        "employee_production_proof_ratio",
    ):
        assert summary[key] == expected
        assert type(summary[key]) is float
    assert summary["planned_employees"] == 2
    assert summary["proven_employees"] == 1
    assert summary["employee_production_window_hours"] == 24
    assert summary["employee_production_workforce_ready"] is False
