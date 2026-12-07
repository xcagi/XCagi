"""Explicit empty browser observations are not omitted assertions."""

import pytest
from pydantic import ValidationError

from app.domain.browser_contract import BrowserCheck, BrowserExecute
from app.domain.browser_receipt import observed_assertion


@pytest.mark.parametrize("kind", ["text", "value"])
@pytest.mark.parametrize("at_step", [False, True])
def test_explicit_empty_observation_is_preserved(kind, at_step):
    locator = {"selector": "#field"}
    check = {"kind": kind, "locator": locator, "expected": ""}
    step = {"action": "fill", "locator": locator, "value": ""}
    plan = {"url": "https://example.invalid/form", "steps": [step], "verify": [check]}
    if at_step:
        step["verify"] = [check]
        plan["verify"] = [{"kind": "visible", "locator": locator}]
    wire = BrowserExecute.model_validate(plan).model_dump(exclude_none=True)
    actual = wire["steps"][0]["verify"][0] if at_step else wire["verify"][0]
    assert actual["expected"] == ""
    assert observed_assertion(actual, "")["status"] == "passed"
    assert observed_assertion(actual, "still filled")["status"] == "failed"


@pytest.mark.parametrize("kind", ["text", "value"])
@pytest.mark.parametrize("extra", [{}, {"expected": None}, {"expected": False}])
def test_omitted_or_nonstring_element_expectations_still_fail(kind, extra):
    with pytest.raises(ValidationError):
        BrowserCheck.model_validate({"kind": kind, "locator": {"selector": "#field"}, **extra})


@pytest.mark.parametrize("extra", [{}, {"expected": ""}, {"expected": None}])
def test_url_requires_nonempty_expectation(extra):
    with pytest.raises(ValidationError):
        BrowserCheck.model_validate({"kind": "url", **extra})


@pytest.mark.parametrize("locator", [None, {}, {"role": "button", "selector": "#field"}])
def test_empty_observation_does_not_relax_locator_contract(locator):
    with pytest.raises(ValidationError):
        BrowserCheck.model_validate({"kind": "value", "locator": locator, "expected": ""})


def test_nonempty_and_visibility_expectations_unchanged():
    locator = {"selector": "#field"}
    assert BrowserCheck(kind="text", locator=locator, expected="saved").expected == "saved"
    assert BrowserCheck(kind="visible", locator=locator).expected == "true"
    assert BrowserCheck(kind="visible", locator=locator, expected="false").expected == "false"
    assert BrowserCheck(kind="url", expected="https://example.invalid").expected
    with pytest.raises(ValidationError):
        BrowserCheck(kind="visible", locator=locator, expected="")
    with pytest.raises(ValidationError):
        BrowserCheck(kind="url", locator=locator, expected="https://example.invalid")


@pytest.mark.parametrize("expected", ["true", "false"])
def test_checked_assertion_receipt_uses_observed_boolean(expected):
    control = BrowserCheck(kind="checked", locator={"label": "Accept"}, expected=expected)
    wire = control.model_dump(exclude_none=True)
    assert observed_assertion(wire, expected == "true")["status"] == "passed"
    assert observed_assertion(wire, expected != "true")["status"] == "failed"


@pytest.mark.parametrize("extra", [{}, {"expected": ""}, {"expected": "yes"}, {"expected": False}])
def test_checked_assertion_requires_explicit_state(extra):
    with pytest.raises(ValidationError):
        BrowserCheck.model_validate({"kind": "checked", "locator": {"label": "Accept"}, **extra})
