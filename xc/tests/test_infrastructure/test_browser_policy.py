"""The two browser entry points retain exact destinations and locator contracts."""

import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.application.tools.browser import allowed_origins
from app.desktop_automation.computer_browser import BrowserTarget, PlaywrightComputer
from app.desktop_automation.computer_browser import _locator as computer_locator
from app.domain.browser_contract import BrowserLocator, BrowserStep
from app.infrastructure.browser.navigation import ExplicitGetNavigation, UnconfirmedRedirect
from app.infrastructure.browser.runtime import _locator as agent_locator
from app.infrastructure.browser.runtime import _origin


@pytest.mark.parametrize(
    "configured,canonical",
    [
        ("https://BÜCHER.example:443/", "https://xn--bcher-kva.example"),
        ("https://faß.example", "https://xn--fa-hia.example"),
        ("https://straße.example", "https://xn--strae-oqa.example"),
        ("https://ς.example", "https://xn--3xa.example"),
        ("https://σ.example", "https://xn--4xa.example"),
        ("https://例え.テスト", "https://xn--r8jz45g.xn--zckzah"),
        ("https://xn--fa-hia.example", "https://xn--fa-hia.example"),
        ("http://EXAMPLE.test:80", "http://example.test"),
        ("https://example.test:8443", "https://example.test:8443"),
        ("https://[2001:0DB8:0:0:0:0:0:1]:443", "https://[2001:db8::1]"),
        ("http://[::1]:0", "http://[::1]:0"),
    ],
)
def test_both_browser_policies_use_the_same_exact_origin(monkeypatch, configured, canonical):
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"tenant-a": [configured]}))
    computer = PlaywrightComputer((configured,))
    assert computer.allowed_origins == allowed_origins("tenant-a") == frozenset({canonical})
    assert computer._allowed(canonical + "/page?request=one")
    assert _origin(canonical + "/page?request=one") == canonical
    assert not computer._allowed("https://another.example/page")


@pytest.mark.parametrize(
    "configured",
    [
        "https://user:secret@example.test",
        "https://example.test\\@another.example",
        "https://*.example.test",
        "https://example..test",
        "https://" + "a" * 64 + ".test",
        "https://xn--.example",
        "https://a\u200db.example",
        "https://%65xample.test",
        "https://example.test\x7f",
        "https://example.test/path",
        "https://example.test?token=secret",
        "https://example.test#fragment",
        "file:///tmp/page.html",
    ],
)
def test_invalid_configured_origins_are_rejected_by_both_entry_points(monkeypatch, configured):
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"tenant-a": [configured]}))
    with pytest.raises(ValueError):
        allowed_origins("tenant-a")
    with pytest.raises(ValueError):
        PlaywrightComputer((configured,))


@pytest.mark.parametrize(
    "configured,wrong,expected",
    [
        ("faß", "fass", "xn--fa-hia"),
        ("straße", "strasse", "xn--strae-oqa"),
        ("ς", "σ", "xn--3xa"),
    ],
)
def test_idna_grant_does_not_authorize_legacy_alias(monkeypatch, configured, wrong, expected):
    configured = f"https://{configured}.example"
    wrong = f"https://{wrong}.example"
    expected = f"https://{expected}.example"
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"tenant-a": [configured]}))
    computer = PlaywrightComputer((configured,))
    assert computer.allowed_origins == allowed_origins("tenant-a") == frozenset({expected})
    assert computer._allowed(expected + "/page")
    assert not computer._allowed(wrong + "/page")
    assert _origin(wrong + "/page") not in allowed_origins("tenant-a")


def test_shared_locator_keeps_css_engine_and_each_entry_point_constraints():
    page = Mock()
    agent_locator(page, {"selector": "#save"})
    computer_locator(page, BrowserTarget(selector="#save"))
    assert page.locator.call_args_list == [(("css=#save",),), (("css=#save",),)]
    for schema in (BrowserLocator, BrowserTarget):
        with pytest.raises(ValidationError):
            schema(selector="#form >> text=Save")
        with pytest.raises(ValidationError):
            schema(role="button", label="Save")
    with pytest.raises(ValidationError):
        BrowserLocator(test_id="save")
    with pytest.raises(ValidationError):
        BrowserTarget(text="Save")
    with pytest.raises(ValidationError):
        BrowserTarget(role="tree")
    assert BrowserLocator(role="tree").role == "tree"


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/page.html",
        "https://user:secret@example.test",
        "https://example.test\\@another.example",
        "https://%65xample.test",
        "https://example.test:invalid",
        "https://example.test\x7f",
    ],
)
def test_mcp_and_native_browser_reject_ambiguous_destination(url):
    from app.domain.autonomy.browser_policy import browser_action_allowed

    assert not browser_action_allowed("browser_navigate", {"url": url})
    assert browser_action_allowed("browser_navigate", {"url": "https://example.test/page"})


def test_desktop_iframe_uses_same_strict_locator():
    page = Mock()
    computer_locator(page, BrowserTarget(selector="#save", frame="#frame"))
    page.frame_locator.assert_called_once_with("css=#frame")
    page.frame_locator.return_value.locator.assert_called_once_with("css=#save")
    with pytest.raises(ValidationError):
        BrowserTarget(selector="#save", frame="#frame >> text=Save")


@pytest.mark.parametrize(
    "actual",
    [
        "https://app.example.test/start?state=two",
        "https://app.example.test/other?state=one",
        "https://app.example.test/a%2Fb?state=one",
    ],
)
def test_redirect_only_belongs_to_the_explicitly_requested_url(actual):
    frame = object()
    route_request = Mock(method="GET", frame=frame, url=actual)
    route_request.is_navigation_request.return_value = True
    navigation = ExplicitGetNavigation("https://app.example.test/start?state=one")
    assert not navigation.intercept(route_request, frame, 302, "/finish")


def test_redirect_response_must_belong_to_the_intercepted_main_frame_request():
    frame = object()
    url = "https://app.example.test/login"
    request = Mock(method="GET", frame=frame, url=url)
    request.is_navigation_request.return_value = True
    navigation = ExplicitGetNavigation(url)
    assert navigation.intercept(request, frame, 302, "/continue")
    with pytest.raises(UnconfirmedRedirect):
        navigation.advance(Mock(request=object()))


@pytest.mark.parametrize("action", ["hover", "dblclick"])
@pytest.mark.parametrize(
    "extra",
    [
        {"value": "not a pointer argument"},
        {"open_tab": "extra"},
        {"confirm": {"origin": "https://app.test", "message_sha256": "a" * 64, "decision": "accept"}},
    ],
)
def test_pointer_gestures_cannot_change_arguments_or_dialog_policy(action, extra):
    with pytest.raises(ValidationError):
        BrowserStep.model_validate({"action": action, "locator": {"selector": "#cell"}, **extra})


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize(
    "location, expected",
    [
        ("?", "/start?"),
        ("/start?", "/start?"),
        ("/next?", "/next?"),
        ("?#next", "/start?#next"),
        ("/next?#next", "/next?#next"),
        ("?new=2", "/start?new=2"),
        ("/next", "/next"),
    ],
)
def test_redirect_query_semantics(status, location, expected):
    origin = "https://app.invalid"
    frame = object()
    request = Mock(method="GET", frame=frame, url=origin + "/start?old=1")
    request.is_navigation_request.return_value = True
    navigation = ExplicitGetNavigation(request.url)
    assert navigation.intercept(request, frame, status, location)
    assert navigation.advance(Mock(request=request))
    assert navigation.url == origin + expected


@pytest.mark.parametrize(
    "start, location",
    [
        ("/start?old=1", "?old=1"),
        ("/start?old=1", "#fragment"),
        ("/start?", "?"),
        ("/start?", "#fragment"),
        ("/start", "https://other.invalid/start?"),
        ("/start", "//other.invalid/start?"),
        ("/start", "/next? "),
        ("/start", "/next\\?"),
    ],
)
def test_redirect_query_policy_negative(start, location):
    frame = object()
    request = Mock(method="GET", frame=frame, url="https://app.invalid" + start)
    request.is_navigation_request.return_value = True
    assert not ExplicitGetNavigation(request.url).intercept(request, frame, 302, location)


def test_empty_query_and_absent_query_are_distinct_but_loop_still_blocked():
    origin = "https://app.invalid"
    frame = object()
    navigation = ExplicitGetNavigation(origin + "/start")
    request = Mock(method="GET", frame=frame, url=navigation.url)
    request.is_navigation_request.return_value = True
    assert navigation.intercept(request, frame, 302, "?")
    assert navigation.advance(Mock(request=request))
    assert navigation.url == origin + "/start?"
    request = Mock(method="GET", frame=frame, url=navigation.url)
    request.is_navigation_request.return_value = True
    assert not navigation.intercept(request, frame, 302, "/start")


@pytest.mark.parametrize("change", ["method", "frame", "is_navigation", "url", "status"])
def test_empty_query_does_not_relax_interception(change):
    origin = "https://app.invalid"
    frame = object()
    url = origin + "/start?old=1"
    request = Mock(method="GET", frame=frame, url=url)
    request.is_navigation_request.return_value = True
    status = 302
    if change == "method":
        request.method = "POST"
    elif change == "frame":
        request.frame = object()
    elif change == "is_navigation":
        request.is_navigation_request.return_value = False
    elif change == "url":
        request.url = origin + "/start?old=2"
    else:
        status = 200
    assert not ExplicitGetNavigation(url).intercept(request, frame, status, "?")


def test_empty_query_response_identity():
    frame = object()
    request = Mock(method="GET", frame=frame, url="https://app.invalid/start?old=1")
    request.is_navigation_request.return_value = True
    navigation = ExplicitGetNavigation(request.url)
    assert navigation.intercept(request, frame, 302, "?")
    with pytest.raises(UnconfirmedRedirect):
        navigation.advance(Mock(request=object()))
