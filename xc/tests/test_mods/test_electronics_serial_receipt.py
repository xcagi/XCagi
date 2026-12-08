"""Electronic serial receipts are a scoped extension of the existing quantity ledger."""
import sqlite3

import pytest
from fastapi import HTTPException

from app.mod_sdk.industry_handover import Receipt, _validate_electronics_serial


@pytest.fixture
def ledger():
    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE receipt (dispatch TEXT, reason TEXT)")
        yield conn


def body(reason="SN1|ABC-1|P|", accepted="1", rejected="0"):
    return Receipt(code="R1", evidence="TEST1", accepted=accepted, rejected=rejected,
                   reason=reason, revision=1)


def current(**changes):
    return {"code": "D1", "expected": "2", "accepted": "0", "rejected": "0",
            "outstanding": "2", **changes}


def test_serial_accepts_one_pass_or_fail_and_preserves_generic_receipt(ledger):
    _validate_electronics_serial(ledger, current(), body(), 1000, 0)
    _validate_electronics_serial(ledger, current(), body("SN1|ABC-2|F|broken", "0", "1"), 0, 1000)
    _validate_electronics_serial(ledger, current(), body("legacy", "0.5", "0"), 500, 0)


@pytest.mark.parametrize("reason,accepted,rejected", [
    ("SN1|A B|P|", 1000, 0), ("SN1|ABC|F|", 0, 1000),
    ("SN1|ABC|P|", 2000, 0), ("SN1|ABC|F|broken", 1000, 0),
    ("SN1|ABC|P|bad|extra", 1000, 0),
])
def test_serial_rejects_invalid_receipt(ledger, reason, accepted, rejected):
    with pytest.raises(HTTPException) as exc:
        _validate_electronics_serial(ledger, current(), body(reason), accepted, rejected)
    assert exc.value.status_code == 422


def test_serial_rejects_duplicate_in_same_dispatch_only(ledger):
    ledger.execute("INSERT INTO receipt VALUES (?,?)", ("D2", "SN1|ABC-1|P|"))
    _validate_electronics_serial(ledger, current(), body(), 1000, 0)
    ledger.execute("INSERT INTO receipt VALUES (?,?)", ("D1", "SN1|ABC-1|F|broken"))
    with pytest.raises(HTTPException) as exc:
        _validate_electronics_serial(ledger, current(), body(), 1000, 0)
    assert exc.value.status_code == 409


def test_serial_rejects_fractional_history_and_corrupt_tag(ledger):
    with pytest.raises(HTTPException) as exc:
        _validate_electronics_serial(ledger, current(accepted="0.5"), body(), 1000, 0)
    assert exc.value.status_code == 422
    ledger.execute("INSERT INTO receipt VALUES (?,?)", ("D1", "SN1|bad"))
    with pytest.raises(HTTPException) as exc:
        _validate_electronics_serial(ledger, current(), body(), 1000, 0)
    assert exc.value.status_code == 409
