"""Market reset and local synchronization must not share a false success receipt."""

import sqlite3
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.domains.auth.account_recovery import AccountRecovery, normalize_email
from app.fastapi_routes.domains.auth.recovery_routes import RecoveryRoutes


@pytest.mark.parametrize(
    "outcomes,market_ok,lookup_error,expected_status,expected_confirmed",
    [
        ([], True, False, 200, 0),
        (["ok", "ok"], True, False, 200, 2),
        (["false"], True, False, 409, 0),
        (["ok", "false"], True, False, 409, 1),
        (["raise", "ok"], True, False, 409, 1),
        (["committed_unconfirmed"], True, False, 409, 0),
        (["ok"], True, True, 409, 0),
        (["ok"], False, False, 400, 0),
    ],
)
def test_market_reset_local_receipt(
    tmp_path, outcomes, market_ok, lookup_error, expected_status, expected_confirmed
):
    db_path = tmp_path / "recovery.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, revision INTEGER NOT NULL)")
        db.executemany("INSERT INTO users VALUES (?, 0)", [(i,) for i in range(len(outcomes))])

    def find_users(_email):
        if lookup_error:
            raise OSError("synthetic lookup failure")
        with sqlite3.connect(db_path) as db:
            return [SimpleNamespace(id=row[0]) for row in db.execute("SELECT id FROM users")]

    def reset(user_id, _password):
        outcome = outcomes[user_id]
        if outcome == "raise":
            raise OSError("synthetic backend failure")
        if outcome in {"ok", "committed_unconfirmed"}:
            with sqlite3.connect(db_path) as db:
                db.execute("UPDATE users SET revision=1 WHERE id=?", (user_id,))
        return {"success": outcome == "ok"}

    backend = MagicMock()
    backend.reset_password.side_effect = reset
    market = AsyncMock(return_value={"success": market_ok})
    recovery = AccountRecovery(
        database=lambda: nullcontext(None),
        backend=lambda: backend,
        normalize_email=normalize_email,
        find_users=find_users,
        sync_passwords=lambda email, password: recovery.sync_local_passwords(email, password),
        send_local_code=lambda email: None,
        send_market_code=AsyncMock(),
        reset_market_password=market,
        recoverable_errors=lambda: (OSError,),
    )
    app = FastAPI()
    app.include_router(RecoveryRoutes(recovery=lambda: recovery).router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/auth/forgot-password/reset",
            json={"email": "a@example.test", "code": "fixture", "new_password": "synthetic"},
        )
    market.assert_awaited_once_with("a@example.test", "fixture", "synthetic")
    assert backend.reset_password.call_count == (len(outcomes) if market_ok and not lookup_error else 0)
    with sqlite3.connect(db_path) as db:
        revisions = [row[0] for row in db.execute("SELECT revision FROM users ORDER BY id")]
    assert revisions == [
        int(market_ok and not lookup_error and item in {"ok", "committed_unconfirmed"})
        for item in outcomes
    ]
    assert response.status_code == expected_status
    payload = response.json()
    assert payload["success"] is (expected_status == 200)
    if expected_status == 200:
        assert payload["data"]["local_users_updated"] == expected_confirmed
    elif expected_status == 409:
        details = payload["error"]["details"]
        assert details["market_reset"] is True
        assert "请勿重复提交原验证码" in payload["error"]["message"]
        if lookup_error:
            assert details["local_sync_status"] == "unknown"
            assert "local_users_updated" not in details
        else:
            assert details["local_sync_status"] == "incomplete"
            assert details["local_users_updated"] == expected_confirmed
            assert details["local_users_unconfirmed"] == len(outcomes) - expected_confirmed
    else:
        assert payload["error"]["code"] == "MARKET_RESET_FAILED"
