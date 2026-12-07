"""The first accepted confirmation owns the desktop login until its one-time consumption."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.user import Session, User
from app.fastapi_routes.domains.auth.auth_routes import router as desktop_auth
from app.fastapi_routes.mobile_extensions.routes_auth import router as mobile_auth
from app.security import auth_qr_login
from app.utils.security.password_hash import generate_password_hash
from tests.fixtures.backend_ci_isolation import trusted_actor


def test_phone_confirmation_binds_one_desktop_session(trusted_actor, monkeypatch):
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    monkeypatch.setenv("SESSION_COOKIE_NAME", "session_id")
    sample_password = "qr-integration-password"
    actors = [trusted_actor(), trusted_actor()]
    factory = actors[0].factory
    with factory.begin() as db:
        names = []
        for actor in actors:
            row = db.get(User, actor.user_id)
            row.password = generate_password_hash(sample_password)
            names.append(row.username)
    app = FastAPI()
    app.include_router(desktop_auth)
    app.include_router(mobile_auth, prefix="/api/mobile/v1")
    with TestClient(app) as desktop:
        issued = desktop.post("/api/auth/qr/issue", json={"account_kind": "personal"}).json()["data"]
        args = {key: issued[key] for key in ("qr_id", "poll_secret")}
        barrier = Barrier(2)
        original_confirm = auth_qr_login.confirm_auth_qr

        def confirm(*args, **kwargs):
            barrier.wait(timeout=15)
            return original_confirm(*args, **kwargs)

        monkeypatch.setattr(auth_qr_login, "confirm_auth_qr", confirm)

        def phone(name):
            with TestClient(app) as client:
                return client.post("/api/mobile/v1/auth/qr/confirm", json={
                    "qr_id": issued["qr_id"], "username": name, "password": sample_password,
                })

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(phone, names))
        assert sorted(item.status_code for item in results) == [200, 400], [
            (item.status_code, item.text) for item in results
        ]
        winner = next(actor for actor, result in zip(actors, results) if result.status_code == 200)
        assert phone(names[0]).status_code == 409
        accepted = desktop.get("/api/auth/qr/status", params=args)
        data = accepted.json()["data"]
        assert data["status"] == "confirmed" and data["user"]["id"] == winner.user_id
        assert accepted.cookies["session_id"] == data["session_id"]
        with factory() as db:
            active_ids = {row.session_id for row in db.query(Session).all()}
            assert active_ids == {a.session_id for a in actors} | {data["session_id"]}
        assert desktop.get("/api/auth/qr/status", params=args).status_code == 404


def test_expiration_is_checked_at_final_consumption(monkeypatch):
    issued = auth_qr_login.issue_auth_qr(ttl_seconds=120)
    qr_id, secret = issued["qr_id"], issued["poll_secret"]
    assert auth_qr_login.confirm_auth_qr(qr_id, session_id="local", login_payload={})
    assert auth_qr_login.poll_auth_qr(qr_id, secret)["status"] == "confirmed"
    monkeypatch.setattr(auth_qr_login.time, "time", lambda: issued["expires_at"] + 1)
    assert auth_qr_login.consume_confirmed_qr(qr_id, secret) == {"status": "expired"}
