from __future__ import annotations

import uuid
from decimal import Decimal


def _auth_headers_for_user() -> tuple[int, dict[str, str]]:
    from modstore_server.auth_service import create_access_token
    from modstore_server.models import User, get_session_factory

    username = f"ai_wallet_{uuid.uuid4().hex[:10]}"
    sf = get_session_factory()
    with sf() as session:
        user = User(
            username=username,
            email=f"{username}@pytest.local",
            password_hash="x",
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        user_id = int(user.id)
    token = create_access_token(user_id, username)
    return user_id, {"Authorization": f"Bearer {token}"}


def _set_wallet_balance(user_id: int, amount: str) -> None:
    from modstore_server.models import Wallet, get_session_factory

    sf = get_session_factory()
    with sf() as session:
        wallet = session.query(Wallet).filter(Wallet.user_id == user_id).first()
        if wallet is None:
            wallet = Wallet(user_id=user_id, balance=Decimal("0.00"))
            session.add(wallet)
            session.flush()
        wallet.balance = Decimal(amount)
        session.commit()


def test_ai_wallet_preauthorize_and_settle_are_idempotent(client):
    user_id, auth_headers = _auth_headers_for_user()
    _set_wallet_balance(user_id, "0.10")

    preauth_body = {
        "amount": 0.03,
        "provider": "xcauto",
        "model": "xcauto-account",
        "request_id": "run-1:llm-1",
        "idempotency_key": "run-1:llm-1:preauth",
    }
    first = client.post("/api/wallet/ai/preauthorize", json=preauth_body, headers=auth_headers)
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["ok"] is True
    assert first_body["balance"] == "0.07"
    hold_no = first_body["hold"]["hold_no"]

    duplicate = client.post("/api/wallet/ai/preauthorize", json=preauth_body, headers=auth_headers)
    assert duplicate.status_code == 200, duplicate.text
    duplicate_body = duplicate.json()
    assert duplicate_body["idempotent"] is True
    assert duplicate_body["hold"]["hold_no"] == hold_no
    assert duplicate_body["balance"] == "0.07"

    settle_body = {
        "hold_no": hold_no,
        "actual_amount": 0.02,
        "idempotency_key": "run-1:llm-1:settle",
    }
    settled = client.post("/api/wallet/ai/settle", json=settle_body, headers=auth_headers)
    assert settled.status_code == 200, settled.text
    assert settled.json()["balance"] == "0.08"
    assert settled.json()["hold"]["status"] == "settled"

    settled_again = client.post("/api/wallet/ai/settle", json=settle_body, headers=auth_headers)
    assert settled_again.status_code == 200, settled_again.text
    assert settled_again.json()["idempotent"] is True
    assert settled_again.json()["balance"] == "0.08"


def test_ai_wallet_refund_settled_hold_is_idempotent(client):
    user_id, auth_headers = _auth_headers_for_user()
    _set_wallet_balance(user_id, "0.10")

    preauth = client.post(
        "/api/wallet/ai/preauthorize",
        json={
            "amount": 0.03,
            "provider": "xcauto",
            "model": "xcauto-account",
            "request_id": "run-refund:tool-1",
            "idempotency_key": "run-refund:tool-1:preauth",
        },
        headers=auth_headers,
    )
    assert preauth.status_code == 200, preauth.text
    hold_no = preauth.json()["hold"]["hold_no"]

    settled = client.post(
        "/api/wallet/ai/settle",
        json={
            "hold_no": hold_no,
            "actual_amount": 0.02,
            "idempotency_key": "run-refund:tool-1:settle",
        },
        headers=auth_headers,
    )
    assert settled.status_code == 200, settled.text
    assert settled.json()["balance"] == "0.08"

    refund_body = {
        "hold_no": hold_no,
        "refund_amount": 0.02,
        "reason": "tool failed",
        "idempotency_key": "run-refund:tool-1:refund",
    }
    refunded = client.post("/api/wallet/ai/refund", json=refund_body, headers=auth_headers)
    assert refunded.status_code == 200, refunded.text
    assert refunded.json()["balance"] == "0.10"
    assert refunded.json()["refund"]["status"] == "refunded"
    assert refunded.json()["refund"]["amount"] == "0.02"

    refunded_again = client.post("/api/wallet/ai/refund", json=refund_body, headers=auth_headers)
    assert refunded_again.status_code == 200, refunded_again.text
    assert refunded_again.json()["idempotent"] is True
    assert refunded_again.json()["balance"] == "0.10"

    mismatch = client.post(
        "/api/wallet/ai/refund", json={**refund_body, "refund_amount": 0.01}, headers=auth_headers
    )
    assert mismatch.status_code == 409
    assert refunded_again.json()["refund"] == refunded.json()["refund"]
    tx_id = refunded.json()["refund"]["refund_transaction_id"]
    listing = client.get("/api/wallet/transactions", headers=auth_headers)
    assert listing.status_code == 200
    rows = [t for t in listing.json()["transactions"] if t["type"] == "ai_refund"]
    assert len(rows) == 1 and rows[0]["id"] == tx_id and str(hold_no) in rows[0]["description"]
    assert rows[0]["status"] == "completed"

    second = client.post(
        "/api/wallet/ai/preauthorize",
        headers=auth_headers,
        json={
            "amount": 0.03,
            "provider": "xcauto",
            "model": "xcauto-account",
            "request_id": "other",
            "idempotency_key": "other:preauth",
        },
    ).json()["hold"]["hold_no"]
    settled_second = client.post(
        "/api/wallet/ai/settle",
        headers=auth_headers,
        json={
            "hold_no": second,
            "actual_amount": 0.02,
            "idempotency_key": "other:settle",
        },
    )
    assert settled_second.status_code == 200
    wrong_hold = client.post(
        "/api/wallet/ai/refund",
        headers=auth_headers,
        json={
            **refund_body,
            "hold_no": second,
        },
    )
    assert wrong_hold.status_code == 409

    over_refund = client.post(
        "/api/wallet/ai/refund",
        json={
            "hold_no": hold_no,
            "refund_amount": 0.01,
            "reason": "duplicate refund",
            "idempotency_key": "run-refund:tool-1:refund-extra",
        },
        headers=auth_headers,
    )
    assert over_refund.status_code == 400
    assert "超过可退余额" in over_refund.text


def test_ai_wallet_preauthorize_rejects_insufficient_balance(client):
    user_id, auth_headers = _auth_headers_for_user()
    _set_wallet_balance(user_id, "0.01")

    r = client.post(
        "/api/wallet/ai/preauthorize",
        json={
            "amount": 0.03,
            "provider": "xcauto",
            "model": "xcauto-account",
            "request_id": "run-low",
            "idempotency_key": "run-low:preauth",
        },
        headers=auth_headers,
    )

    assert r.status_code == 402
    assert "余额不足" in r.text


def test_settlement_and_readback_bind_the_original_transactions(client):
    from modstore_server.models import Transaction, Wallet, get_session_factory

    owner_id, owner = _auth_headers_for_user()
    _, other_user = _auth_headers_for_user()
    _set_wallet_balance(owner_id, "1.00")
    sf = get_session_factory()
    base = "/api/wallet/ai"
    preauth = {
        "amount": "0.07",
        "request_id": "origin",
        "model": "test-model",
        "provider": "test",
        "idempotency_key": "origin:preauth",
    }

    def post(operation, body, expected=200):
        reply = client.post(f"{base}/{operation}", headers=owner, json=body)
        assert reply.status_code == expected, reply.text
        return reply.json()

    hold = post("preauthorize", preauth)["hold"]
    path = f"{base}/holds/{hold['hold_no']}"
    assert client.get(path, headers=owner).json()["hold"] == hold
    assert client.get(path, headers=other_user).status_code == 404
    for field, value in (
        ("amount", "0.09"),
        ("request_id", "foreign"),
        ("model", "other"),
        ("provider", "other"),
    ):
        post("preauthorize", {**preauth, field: value}, 409)

    second = post(
        "preauthorize", {**preauth, "request_id": "second", "idempotency_key": "second:preauth"}
    )["hold"]
    settlement = {
        "hold_no": hold["hold_no"],
        "actual_amount": "0.07",
        "idempotency_key": "origin:settle",
    }
    confirmed = post("settle", settlement)["hold"]
    assert confirmed["request_id"] == "origin" and confirmed["status"] == "settled"
    assert (
        confirmed["settled_amount"] == "0.07"
        and confirmed["preauth_transaction_id"] == hold["preauth_transaction_id"]
    )
    assert confirmed["settlement_transaction_id"] > 0
    post("settle", {**settlement, "actual_amount": "0.06"}, 409)
    post("settle", {**settlement, "hold_no": second["hold_no"]}, 409)
    post("settle", {**settlement, "idempotency_key": "another:settle"}, 409)
    assert post("settle", settlement)["hold"] == confirmed
    assert post("preauthorize", preauth)["hold"] == confirmed
    assert client.get(path, headers=owner).json()["hold"] == confirmed

    release = {"hold_no": second["hold_no"], "reason": "test", "idempotency_key": "second:release"}
    assert post("release", release)["hold"]["status"] == "released"
    post(
        "settle",
        {**settlement, "hold_no": second["hold_no"], "idempotency_key": "second:settle"},
        409,
    )
    assert (
        post("release", {**release, "idempotency_key": "repeat:release"})["hold"]["status"]
        == "released"
    )
    assert (
        post(
            "release", {**release, "hold_no": hold["hold_no"], "idempotency_key": "first:release"}
        )["hold"]
        == confirmed
    )
    with sf() as independent:
        original = independent.get(Transaction, confirmed["preauth_transaction_id"])
        actual = independent.get(Transaction, confirmed["settlement_transaction_id"])
        assert (actual.user_id, actual.amount, actual.idempotency_key, actual.status) == (
            owner_id,
            Decimal("0.00"),
            "origin:settle",
            "completed",
        )
        assert original.amount == Decimal("-0.07") and original.idempotency_key == "origin:preauth"
        assert independent.query(Wallet).filter_by(user_id=owner_id).one().balance == Decimal(
            "0.93"
        )
        assert (
            independent.query(Transaction).filter_by(user_id=owner_id, txn_type="ai_settle").count()
            == 1
        )

        # Old holds must still be recoverable on an active account beyond the last 200 rows.
        from modstore_server.api.market_routes import _ai_wallet_meta

        for i in range(205):
            for kind in ("ai_preauth", "ai_settle"):
                independent.add(
                    Transaction(
                        user_id=owner_id,
                        amount=0,
                        txn_type=kind,
                        status="completed",
                        description=_ai_wallet_meta(hold_no=f"AIH-OTHER-{i}"),
                        idempotency_key=f"history-{kind}-{i}",
                    )
                )
        independent.commit()

    assert client.get(path, headers=owner).json()["hold"] == confirmed
    assert post("settle", settlement)["hold"] == confirmed

    # If the persisted record and its signed ledger delta disagree, a retry cannot certify it.
    with sf() as independent:
        actual = independent.get(Transaction, confirmed["settlement_transaction_id"])
        actual.description = _ai_wallet_meta(hold_no=hold["hold_no"], actual_amount="0.09")
        independent.commit()
    assert client.get(path, headers=owner).status_code == 409
    post("settle", settlement, 409)
