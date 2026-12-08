"""QR expiration retention and normal authentication contract regression."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.security import auth_qr_login as module


@pytest.fixture
def qr(monkeypatch):
    monkeypatch.setattr(module, "_qr_sessions", {})
    if hasattr(module, "_deadlines"):
        monkeypatch.setattr(module, "_deadlines", [])
    clock = SimpleNamespace(now=1000000)
    monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock.now))
    return module, clock


@pytest.mark.parametrize("kind", ["enterprise", "personal", "admin"])
def test_once(qr, kind):
    q, c = qr
    r = q.issue_auth_qr(account_kind=kind)
    i, s = r["qr_id"], r["poll_secret"]
    assert q.poll_auth_qr(i, "wrong") is None
    assert q.consume_confirmed_qr(i, "wrong") is None
    assert q.poll_auth_qr(i, s)["account_kind"] == kind
    assert q.confirm_auth_qr(i, session_id="first", login_payload={"synthetic": 1})
    assert not q.confirm_auth_qr(i, session_id="second", login_payload={})
    assert q.consume_confirmed_qr(i, s)["session_id"] == "first"
    assert q.consume_confirmed_qr(i, s) is None


@pytest.mark.parametrize("confirmed", [False, True])
def test_expiration_and_payload(qr, confirmed):
    q, c = qr
    r = q.issue_auth_qr(client_hint="synthetic")
    i, s = r["qr_id"], r["poll_secret"]
    if confirmed:
        assert q.confirm_auth_qr(i, session_id="synthetic", login_payload={"synthetic": True})
    c.now = r["expires_at"]
    assert q.poll_auth_qr(i, s)["status"] == ("confirmed" if confirmed else "pending")
    c.now += 1
    row = q.poll_auth_qr(i, s)
    assert row["status"] == "expired"
    assert row["login_payload"] is None
    assert row["session_id"] is None
    assert row["client_hint"] == ""
    assert q.consume_confirmed_qr(i, s) == {"status": "expired"}
    assert q.poll_auth_qr(i, "wrong") is None
    assert not q.confirm_auth_qr(i, session_id="synthetic", login_payload={})
    c.now += 120
    assert q.poll_auth_qr(i, s) is None


def test_expiry_reclaims_on_other_issue(qr):
    q, c = qr
    r = q.issue_auth_qr()
    assert q.confirm_auth_qr(r["qr_id"], session_id="synthetic", login_payload={"synthetic": 1})
    c.now += 121
    q.issue_auth_qr()
    assert q._qr_sessions[r["qr_id"]]["login_payload"] is None
    c.now += 120
    q.issue_auth_qr()
    assert r["qr_id"] not in q._qr_sessions


@pytest.mark.parametrize("workers", [1, 4, 16])
def test_concurrent_consume(qr, workers):
    q, c = qr
    r = q.issue_auth_qr()
    i, s = r["qr_id"], r["poll_secret"]
    assert q.confirm_auth_qr(i, session_id="synthetic", login_payload={})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _: q.consume_confirmed_qr(i, s), range(32)))
    assert sum(x is not None for x in results) == 1


@pytest.mark.parametrize("group", range(3))
def test_history_reclaims(qr, group):
    q, c = qr
    for j in range(20000):
        r = q.issue_auth_qr()
        if j % 2 == 0:
            assert q.confirm_auth_qr(r["qr_id"], session_id="synthetic", login_payload={"synthetic": 1})
        c.now += 121
        assert q.consume_confirmed_qr(r["qr_id"], r["poll_secret"]) == {"status": "expired"}
    c.now += 241
    assert q.poll_auth_qr(r["qr_id"], r["poll_secret"]) is None
    assert not q._qr_sessions
    assert not getattr(q, "_deadlines", [])


def test_consumed_deadline_reclaims(qr):
    q, c = qr
    for _ in range(2000):
        r = q.issue_auth_qr()
        assert q.confirm_auth_qr(r["qr_id"], session_id="synthetic", login_payload={})
        assert q.consume_confirmed_qr(r["qr_id"], r["poll_secret"])["status"] == "confirmed"
    assert not q._qr_sessions
    c.now += 121
    assert q.get_auth_qr("missing") is None
    assert not getattr(q, "_deadlines", [])


def test_mixed_ttl(qr):
    q, c = qr
    long = q.issue_auth_qr(ttl_seconds=500)
    short = q.issue_auth_qr(ttl_seconds=1)
    c.now += 122
    assert q.get_auth_qr(short["qr_id"]) is None
    assert q.poll_auth_qr(long["qr_id"], long["poll_secret"])["status"] == "pending"
