import json

import pytest
from fastapi import HTTPException

from app.mod_sdk.industry_handover import Receipt, _validate_textile_cut


def current(**changes):
    return {"subject": "A BLUE M LOT7", "unit": "件", "expected": "10",
            "accepted": "0", "rejected": "0", "outstanding": "10", **changes}


def body(fields):
    return Receipt(code="R1", evidence="PROOF1", accepted="3", rejected="3",
                   reason="TX1|" + json.dumps(fields, ensure_ascii=False), revision=1)


def test_cut_classifications():
    _validate_textile_cut(current(), body(["A BLUE M LOT7", 1, 1, 1]), 3000, 3000)
    _validate_textile_cut(current(unit="包"), body(["WRONG", 0, 0, 0]), 0, 6000)
    _validate_textile_cut(current(), body([]).model_copy(update={"reason": "legacy"}), 500, 0)


@pytest.mark.parametrize("fields,a,b", [
    (["WRONG", 0, 0, 0], 1000, 2000),
    (["WRONG", 1, 0, 0], 0, 1000),
    (["A BLUE M LOT7", 1, 1, 1], 2000, 2000),
    (["A BLUE M LOT7", True, 0, 0], 0, 1000),
    (["A BLUE M LOT7", -1, 0, 0], 0, 1000),
    (["A BLUE M LOT7", 0, 0, 0], 500, 0),
    (["A\nB", 0, 0, 0], 0, 1000),
    ([], 1000, 0),
])
def test_invalid_cut_receipt(fields, a, b):
    with pytest.raises(HTTPException) as exc:
        _validate_textile_cut(current(), body(fields), a, b)
    assert exc.value.status_code == 422


def test_fractional_history():
    with pytest.raises(HTTPException):
        _validate_textile_cut(current(outstanding="9.5"), body(["A BLUE M LOT7", 1, 1, 1]), 3000, 3000)
