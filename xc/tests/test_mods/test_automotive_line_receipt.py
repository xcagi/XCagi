"""Line-side labels use the original handover transaction and receipt format."""
import json
import pytest
from fastapi import HTTPException
from app.mod_sdk.industry_handover import Receipt, _validate_automotive_label


def current(**changes):
    return {"subject": "P123 LOT-8", "unit": "件", "expected": "5", "accepted": "0",
            "rejected": "0", "outstanding": "5", **changes}


def body(actual="P123 LOT-8", note="破损"):
    return Receipt(code="R1", evidence="PROOF1", accepted="2", rejected="1",
                   reason="LS1|" + json.dumps([actual, note], ensure_ascii=False), revision=1)


def test_match_and_mismatch():
    _validate_automotive_label(current(), body(), 2000, 1000)
    _validate_automotive_label(current(), body("WRONG", "标签不符"), 0, 3000)
    _validate_automotive_label(current(), body().model_copy(update={"reason": "legacy"}), 500, 0)


@pytest.mark.parametrize("actual,note,a,b", [
    ("WRONG", "标签不符", 1000, 2000), ("P123 LOT-8", "", 2000, 1000),
    ("P123 LOT-8", "破损", 500, 1000), ("A\nB", "差异", 0, 1000),
    ("", "差异", 0, 1000), ("x"*161, "差异", 0, 1000),
])
def test_invalid_label(actual, note, a, b):
    with pytest.raises(HTTPException) as exc:
        _validate_automotive_label(current(), body(actual, note), a, b)
    assert exc.value.status_code == 422


def test_malformed_tag_and_fractional_history():
    with pytest.raises(HTTPException):
        _validate_automotive_label(current(), body().model_copy(update={"reason": "LS1|{}"}), 1000, 0)
    with pytest.raises(HTTPException):
        _validate_automotive_label(current(outstanding="4.5"), body(), 2000, 1000)
