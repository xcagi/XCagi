from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.security import mobile_pairing as pairing


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1000)
    monkeypatch.setattr(pairing, "time", SimpleNamespace(time=lambda: now.value))
    monkeypatch.setattr(pairing, "_nonces", {})
    monkeypatch.setattr(pairing, "_short_codes", {})
    return now


def issue(ttl=300):
    return pairing.issue_pairing_nonce("127.0.0.1", 5000, ttl)


@pytest.mark.parametrize("mode", ["lookup", "shortcode", "nonce"])
def test_expired_access_releases_both_indexes(clock, mode):
    rec = issue()
    clock.value += 301
    if mode == "lookup":
        result = pairing.lookup_by_shortcode(rec["shortCode"])
    elif mode == "shortcode":
        result = pairing.consume_by_shortcode(rec["shortCode"])
    else:
        result = pairing.consume_pairing_nonce(rec["nonce"])
    assert result is None
    assert not pairing._nonces
    assert not pairing._short_codes


def test_refresh_prunes_expired_but_preserves_live(clock):
    live = issue(10_000)
    for _ in range(30):
        issue()
        clock.value += 301
    latest = issue()
    assert set(pairing._nonces) == {live["nonce"], latest["nonce"]}
    assert pairing.lookup_by_shortcode(live["shortCode"]) == live
    assert set(pairing._short_codes.values()) == set(pairing._nonces)


def test_expiry_boundary_and_single_consumption(clock):
    rec = issue()
    clock.value += 300
    assert pairing.lookup_by_shortcode(rec["shortCode"]) == rec
    assert pairing.consume_by_shortcode(rec["shortCode"]) == rec
    assert pairing.consume_pairing_nonce(rec["nonce"]) is None
    assert not pairing._short_codes


def test_reused_code_not_removed_by_old_nonce(clock, monkeypatch):
    monkeypatch.setattr(pairing.random, "randint", lambda *_: 123456)
    old = issue()
    clock.value += 301
    new = issue()
    assert pairing.consume_pairing_nonce(old["nonce"]) is None
    assert pairing.lookup_by_shortcode("123456") == new


def test_collision_does_not_replace_live_binding(clock, monkeypatch):
    monkeypatch.setattr(pairing.random, "randint", lambda *_: 123456)
    old = issue()
    with pytest.raises(RuntimeError):
        issue()
    assert pairing.lookup_by_shortcode("123456") == old
    assert len(pairing._nonces) == 1


def test_payload_is_independent_of_stored_binding(clock):
    rec = issue()
    code = rec["shortCode"]
    rec["shortCode"] = "000000"
    assert pairing.lookup_by_shortcode(code)["shortCode"] == code
    assert pairing.consume_by_shortcode(code)["shortCode"] == code
    assert not pairing._short_codes


def test_concurrent_issuance_and_consumption(clock):
    with ThreadPoolExecutor(max_workers=8) as pool:
        records = list(pool.map(lambda _: issue(), range(128)))
        assert len({rec["shortCode"] for rec in records}) == 128
        target = records[0]
        results = list(
            pool.map(lambda _: pairing.consume_by_shortcode(target["shortCode"]), range(64))
        )
    assert sum(result is not None for result in results) == 1
    assert len(pairing._nonces) == len(pairing._short_codes) == 127
