"""The operator's rollback route uses real account sessions and retained Ed25519 archives."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.mods import install_receipts as installs
from app.infrastructure.mods import trusted_keys
from app.middleware.csrf import CSRFMiddleware

MID = "unknown-ui-fixture"


@pytest.fixture
def rollback(signed_runtime_mod, monkeypatch):
    from app.fastapi_routes import mods_routes
    from app.infrastructure.mods import mod_manager

    monkeypatch.setattr(mod_manager, "is_mods_disabled", lambda: False)
    manager = mod_manager.ModManager(mods_root=str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(mods_routes, "router", None)
    app = FastAPI()
    app.include_router(mods_routes.get_mods_router())
    app.add_middleware(CSRFMiddleware)
    with TestClient(app) as client:
        client.cookies.set("csrf_token", "fixture-csrf-token")

        def post(version="2", target="1", session="mod-session-1", preview=False):
            client.cookies.set("session_id", session)
            if preview:
                return client.get(f"/api/mods/{MID}/rollback")
            return client.post(
                f"/api/mods/{MID}/rollback",
                params={"from_version": version, "to_version": target},
                headers={"X-CSRF-Token": "fixture-csrf-token"},
            )

        yield post


def test_signed_rollback_keeps_running_version_until_restart(
    rollback, signed_runtime_mod, tmp_path
):
    root = str(signed_runtime_mod.root)
    target = signed_runtime_mod.install(version="1", content="old")
    initial = installs.read_verified_install(MID, mods_root=root)
    signed_runtime_mod.install(version="2", content="new")
    assert rollback(preview=True).json()["data"] == {
        "from_version": "2",
        "to_version": "1",
        "cancel_pending": False,
    }
    result = rollback()
    assert result.status_code == 200, result.text
    assert result.json()["data"]["requires_restart"] is True
    assert (target / "frontend/runtime/index.js").read_text() == "new"
    pending = installs.read_verified_install(MID, mods_root=root)
    assert pending["package_sha256"] == initial["package_sha256"]
    assert installs.read_verified_active_install(MID, mods_root=root)["package_version"] == "2"
    assert installs.activate_pending_install(MID, mods_root=root) is False
    assert rollback().status_code == 409
    public_key = tmp_path / "rollback-public.pem"
    public_key.write_bytes(
        trusted_keys.load_trusted_public_keys()[0].public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from app.infrastructure.mods.install_receipts import activate_pending_install; "
            "sys.exit(0 if activate_pending_install(sys.argv[1], mods_root=sys.argv[2]) else 1)",
            MID,
            root,
        ],
        check=True,
        timeout=30,
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "XCAGI_MOD_PUBLIC_KEY": str(public_key)},
    )
    assert (target / "frontend/runtime/index.js").read_text() == "old"
    assert (
        installs.read_verified_install(MID, mods_root=root)["package_sha256"]
        == initial["package_sha256"]
    )


def test_signed_rollback_cancels_unactivated_update(rollback, signed_runtime_mod):
    root = str(signed_runtime_mod.root)
    target = signed_runtime_mod.install(version="1", content="old")
    signed_runtime_mod.install(version="2", content="new", loaded=True)
    pending = Path(installs.read_verified_install(MID, mods_root=root)["installed_root"])
    assert rollback(preview=True).json()["data"]["cancel_pending"] is True
    result = rollback()
    assert result.status_code == 200, result.text
    assert result.json()["data"]["requires_restart"] is False
    assert not pending.exists()
    assert (target / "frontend/runtime/index.js").read_text() == "old"
    assert installs.read_verified_install(MID, mods_root=root)["package_version"] == "1"


@pytest.mark.parametrize(
    "case,expected",
    [
        ("wrong-owner", 403),
        ("revoked", 403),
        ("stale", 409),
        ("unknown", 409),
        ("unsigned", 409),
        ("archive", 409),
        ("legacy", 409),
    ],
)
def test_rollback_rejections_leave_verified_current_version(
    rollback, signed_runtime_mod, mod_accounts, case, expected
):
    from sqlalchemy import update

    from app.db.models.user import Session

    root = str(signed_runtime_mod.root)
    signed_runtime_mod.install(version="1", content="old", signed=case != "unsigned")
    target = signed_runtime_mod.install(version="2", content="new")
    current = installs.read_verified_install(MID, mods_root=root)
    state = signed_runtime_mod.root / ".install-receipts" / MID
    if case == "archive":
        (state / (current["previous_active"]["package_sha256"] + ".zip")).write_bytes(b"incomplete")
    if case == "legacy":
        receipt = state / "receipt.json"
        record = json.loads(receipt.read_text())
        del record["previous_active"]
        receipt.write_text(json.dumps(record))
    if case == "revoked":
        with mod_accounts.sessions.begin() as db:
            db.execute(
                update(Session)
                .where(Session.session_id == "mod-session-1")
                .values(entitled_mod_ids_json="[]")
            )
    result = rollback(
        version="3" if case == "stale" else "2",
        target="0" if case == "unknown" else "1",
        session="mod-session-2" if case == "wrong-owner" else "mod-session-1",
    )
    assert result.status_code == expected, result.text
    if case not in {"stale", "unknown"}:
        preview = rollback(
            session="mod-session-2" if case == "wrong-owner" else "mod-session-1", preview=True
        )
        assert preview.status_code == expected
        assert "data" not in preview.json()
    assert (target / "frontend/runtime/index.js").read_text() == "new"
    verified = installs.read_verified_install(MID, mods_root=root)
    assert verified["package_sha256"] == current["package_sha256"]
    assert verified["requires_restart"] is False


def test_cancelled_update_preserves_the_active_versions_prior_rollback(
    rollback, signed_runtime_mod
):
    signed_runtime_mod.install(version="1", content="old")
    signed_runtime_mod.install(version="2", content="active")
    signed_runtime_mod.install(version="3", content="pending", loaded=True)
    assert rollback(version="3", target="2").json()["data"]["requires_restart"] is False
    assert rollback(preview=True).json()["data"] == {
        "from_version": "2",
        "to_version": "1",
        "cancel_pending": False,
    }
    assert rollback().json()["data"]["requires_restart"] is True


def test_only_host_admin_can_roll_back_unowned_global_install(
    rollback, signed_runtime_mod, mod_accounts, tmp_path
):
    from sqlalchemy import update

    from app.db.models.user import User

    for version in ("1", "2"):
        source = tmp_path / ("global-" + version)
        source.mkdir()
        (source / "manifest.json").write_text(
            json.dumps({"id": MID, "name": "Global", "version": version, "scope": "global"})
        )
        signed_runtime_mod.install(version=version, owner="", source=source)
    assert rollback(preview=True).status_code == 403
    assert rollback().status_code == 403
    with mod_accounts.sessions.begin() as db:
        db.execute(update(User).where(User.id == 1).values(tier="admin", role="admin"))
    assert rollback(preview=True).status_code == 200
    assert rollback().json()["data"]["requires_restart"] is True
