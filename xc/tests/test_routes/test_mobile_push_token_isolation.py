"""FCM destination ownership: preserve account-scoped outbox and fail closed on ambiguity."""

from __future__ import annotations

from itertools import product

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.models.mobile_device import MobileDeviceToken
from app.domain.shared_services import mobile_push


@pytest.fixture
def push_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'push.db'}")
    MobileDeviceToken.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.session.get_host_db", factory.begin)
    sent = []
    queued = []

    def send(tokens, title, body, data=None):
        sent.append(list(tokens))
        return bool(tokens)

    def enqueue(user_id, title, body, data=None):
        queued.append((user_id, title, body))
        return True

    monkeypatch.setattr(mobile_push, "send_fcm", send)
    monkeypatch.setattr(mobile_push, "enqueue_outbox", enqueue)
    yield factory, sent, queued
    engine.dispose()


def _device(user_id, key, kind, provider="fcm"):
    return MobileDeviceToken(
        user_id=user_id,
        fcm_token="shared-token" if kind == "legacy" else key,
        push_token="" if kind == "legacy" else "shared-token",
        push_provider=provider,
    )


@pytest.mark.parametrize(
    "source, other, provider, same_owner",
    tuple(product(("primary", "legacy"), ("primary", "legacy"), ("fcm", " FCM ", "other"), (True, False))),
)
def test_push_target_owner_conflicts(push_db, source, other, provider, same_owner):
    factory, sent, queued = push_db
    with factory.begin() as db:
        db.add(_device(1, "first-key", source))
        # The legacy uniqueness constraint prevents duplicate identical
        # legacy keys for the same user; one binding already represents it.
        if not (same_owner and source == other == "legacy"):
            db.add(_device(1 if same_owner else 2, "second-key", other, provider))
        db.add(MobileDeviceToken(user_id=1, fcm_token="unique-token"))
    result = mobile_push.notify_user(1, "synthetic title", "synthetic body")
    assert "unique-token" in sent[-1]
    assert ("shared-token" in sent[-1]) == (same_owner or provider == "other")
    assert result == {"fcm": True, "outbox": True}
    assert queued == [(1, "synthetic title", "synthetic body")]
    if not same_owner and provider != "other":
        assert mobile_push.notify_user(2, "other title", "other body") == {
            "fcm": False, "outbox": True
        }
        assert sent[-1] == []
        assert queued[-1] == (2, "other title", "other body")
    with factory.begin() as db:
        expected = 2 if same_owner and source == other == "legacy" else 3
        assert db.query(MobileDeviceToken).count() == expected


def test_shared_target_resumes_after_authorized_binding_removal(push_db):
    factory, sent, queued = push_db
    with factory.begin() as db:
        db.add_all([_device(1, "first-key", "legacy"), _device(2, "second-key", "primary")])
    assert mobile_push.notify_user(1, "old", "body") == {"fcm": False, "outbox": True}
    assert mobile_push.notify_user(2, "new", "body") == {"fcm": False, "outbox": True}
    assert sent == [[], []]
    with factory.begin() as db:
        db.query(MobileDeviceToken).filter_by(user_id=1, fcm_token="shared-token").delete()
    assert mobile_push.notify_user(2, "new", "body") == {"fcm": True, "outbox": True}
    assert sent[-1] == ["shared-token"]
    assert queued[-1] == (2, "new", "body")
