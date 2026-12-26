"""Real signed-package upgrade, restart and tamper boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure.mods import install_receipts as receipts
from app.infrastructure.mods.package import ModPackage


@pytest.fixture
def signed_mod(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    secret = tmp_path / "test-key.pem"
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys",
        lambda: [key.public_key()],
    )
    root = tmp_path / "mods"
    root.mkdir()

    def install(
        version, content, *, loaded=False, owner="tenant:1", signed=True, mod_id="fixture-mod"
    ):
        source = tmp_path / ("source-" + version)
        source.mkdir(exist_ok=True)
        manifest = {"id": mod_id, "name": "Fixture", "version": version}
        (source / "manifest.json").write_text(json.dumps(manifest))
        (source / "logic.py").write_text(content)
        package = ModPackage(str(source)).create_package(
            str(tmp_path / "packages"),
            include_signature=signed,
            private_key=str(secret) if signed else None,
        )
        return receipts.install_extracted(
            mods_root=str(root),
            extracted_root=str(source),
            manifest=manifest,
            package_path=package,
            verify_signature=signed,
            was_loaded=loaded,
            owner_scope=owner,
        )

    return root, install


def test_revoke_session_entitlement_blocks_next_request_to_running_signed_mod(
    signed_mod, tmp_path, monkeypatch
):
    from datetime import timedelta

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.infrastructure.mods import mod_manager
    from app.middleware.customer_mod_scope import CustomerModScopeMiddleware
    from app.utils.time import utc_now_naive

    root, install = signed_mod
    manager = mod_manager.ModManager(str(root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    mod_id = "sz-qsm-pro"
    engine = create_engine(f"sqlite:///{tmp_path / 'enterprise.db'}")
    User.__table__.create(engine)
    UserSession.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.session.get_host_db", factory)
    monkeypatch.setattr(
        "app.mod_sdk.runtime_frontend.authenticated_owner", lambda request: "tenant:7"
    )
    headers = {"X-Session-ID": "mod-entitlement-session"}
    with factory.begin() as db:
        db.add(User(id=1, username="mod-owner", password="unused", tenant_id=7))
        db.flush()
        db.add(
            UserSession(
                id=1,
                user_id=1,
                session_id=headers["X-Session-ID"],
                market_user_id=78,
                expires_at=utc_now_naive() + timedelta(hours=1),
                entitled_mod_ids_json=json.dumps([mod_id]),
            )
        )
    install("1.0.0", "fixture", mod_id=mod_id, owner="tenant:7")
    receipts.mark_runtime_loaded(mod_id, mods_root=str(root), api_registered=True)
    calls = []
    app = FastAPI()
    app.add_middleware(CustomerModScopeMiddleware)
    path = f"/api/mod/{mod_id}/records"

    @app.get(path)
    def records():
        calls.append(mod_id)
        return {"total": 2}

    with TestClient(app) as client:
        assert client.get(path, headers=headers).json() == {"total": 2}
        with factory.begin() as db:
            db.get(UserSession, 1).entitled_mod_ids_json = "[]"
        assert client.get(path, headers=headers).status_code == 403
    engine.dispose()
    assert calls == [mod_id]
    assert receipts.read_verified_install(mod_id)["runtime_status"] == "running"


def test_running_upgrade_keeps_old_code_until_new_process(signed_mod, monkeypatch):
    root, install = signed_mod
    assert install("1.0.0", "old") is False
    receipts.mark_runtime_loaded("fixture-mod", mods_root=str(root), api_registered=True)
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["runtime_status"]
        == "running"
    )
    assert install("1.1.0", "new", loaded=True) is True
    assert (root / "fixture-mod/logic.py").read_text() == "old"
    staged = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    assert staged["requires_restart"] is True
    assert staged["package_version"] == "1.1.0"
    assert receipts.activate_pending_install("fixture-mod", mods_root=str(root)) is False
    monkeypatch.setattr(receipts, "PROCESS_ID", "new-process")
    assert receipts.activate_pending_install("fixture-mod", mods_root=str(root)) is True
    assert (root / "fixture-mod/logic.py").read_text() == "new"
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["runtime_status"]
        == "installed"
    )
    receipts.mark_runtime_loaded("fixture-mod", mods_root=str(root), api_registered=True)
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["runtime_status"]
        == "running"
    )
    previous = list((root / ".install-receipts/fixture-mod").glob("previous-*/logic.py"))
    assert any(path.read_text() == "old" for path in previous)


def test_owner_and_immutable_version_reject_before_replacing_data(signed_mod):
    root, install = signed_mod
    install("1.0.0", "old")
    with pytest.raises(ValueError, match="another owner"):
        install("1.1.0", "new", owner="tenant:2")
    with pytest.raises(ValueError, match="different package bytes"):
        install("1.0.0", "changed")
    assert (root / "fixture-mod/logic.py").read_text() == "old"


def test_modified_installed_file_and_unsigned_package_have_no_trusted_receipt(signed_mod):
    root, install = signed_mod
    install("1.0.0", "old")
    (root / "fixture-mod/logic.py").write_text("changed")
    assert receipts.read_verified_install("fixture-mod", mods_root=str(root)) is None
    install("1.1.0", "unsigned", signed=False)
    assert receipts.read_verified_install("fixture-mod", mods_root=str(root)) is None


def test_modified_staged_file_prevents_restart_activation(signed_mod, monkeypatch):
    root, install = signed_mod
    install("1.0.0", "old")
    install("1.1.0", "new", loaded=True)
    staged = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    (Path(staged["installed_root"]) / "logic.py").write_text("tampered")
    monkeypatch.setattr(receipts, "PROCESS_ID", "new-process")
    with pytest.raises(ValueError, match="changed"):
        receipts.activate_pending_install("fixture-mod", mods_root=str(root))
    assert (root / "fixture-mod/logic.py").read_text() == "old"


def test_previous_process_running_record_is_not_current_running_evidence(signed_mod, monkeypatch):
    root, install = signed_mod
    install("1.0.0", "old")
    receipts.mark_runtime_loaded("fixture-mod", mods_root=str(root), api_registered=True)
    monkeypatch.setattr(receipts, "PROCESS_ID", "new-process")
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["runtime_status"]
        == "installed"
    )


def test_unsigned_extra_code_invalidates_runtime_receipt(signed_mod):
    root, install = signed_mod
    install("1.0.0", "verified")
    (root / "fixture-mod/injected.py").write_text("unverified code")
    assert receipts.read_verified_install("fixture-mod", mods_root=str(root)) is None


def test_missing_install_can_be_repaired_with_the_exact_retained_signed_package(
    signed_mod, tmp_path
):
    import shutil

    root, install = signed_mod
    install("1.0.0", "verified")
    row = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    archive = root / ".install-receipts/fixture-mod" / (row["package_sha256"] + ".zip")
    shutil.rmtree(root / "fixture-mod")
    source = tmp_path / "source-1.0.0"
    receipts.install_extracted(
        mods_root=str(root),
        extracted_root=str(source),
        manifest=json.loads((source / "manifest.json").read_text()),
        package_path=str(archive),
        verify_signature=True,
        was_loaded=False,
        owner_scope="tenant:1",
    )
    assert (root / "fixture-mod/logic.py").read_text() == "verified"
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["package_sha256"]
        == row["package_sha256"]
    )


def test_changed_extraction_is_rejected_before_any_install(signed_mod, tmp_path):
    root, install = signed_mod
    install("1.0.0", "verified")
    row = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    archive = root / ".install-receipts/fixture-mod" / (row["package_sha256"] + ".zip")
    source = tmp_path / "source-1.0.0"
    (source / "logic.py").write_text("different extraction")
    with pytest.raises(ValueError, match="Extracted files"):
        receipts.install_extracted(
            mods_root=str(root),
            extracted_root=str(source),
            manifest=json.loads((source / "manifest.json").read_text()),
            package_path=str(archive),
            verify_signature=True,
            was_loaded=False,
            owner_scope="tenant:1",
        )
    assert (root / "fixture-mod/logic.py").read_text() == "verified"


def _fail_publication(monkeypatch, state, failure):
    replace = receipts.os.replace

    def replace_except_publication(source, destination):
        path = Path(destination)
        if path.parent == state and (
            (failure == "receipt" and path.name == "receipt.json")
            or (failure == "archive" and path.suffix == ".zip")
        ):
            raise OSError("simulated publication failure")
        return replace(source, destination)

    monkeypatch.setattr(receipts.os, "replace", replace_except_publication)


@pytest.mark.parametrize("failure", ["receipt", "archive"])
@pytest.mark.parametrize("previously_installed", [False, True])
def test_failed_install_publication_preserves_previous_install(
    signed_mod, monkeypatch, failure, previously_installed
):
    root, install = signed_mod
    state = root / ".install-receipts/fixture-mod"
    target = root / "fixture-mod"
    if previously_installed:
        install("1.0.0", "old")
    old_receipt = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    with monkeypatch.context() as faults:
        _fail_publication(faults, state, failure)
        with pytest.raises(OSError, match="simulated publication failure"):
            install("1.1.0", "new")

    assert receipts.read_verified_install("fixture-mod", mods_root=str(root)) == old_receipt
    if previously_installed:
        assert (target / "logic.py").read_text() == "old"
    else:
        assert not target.exists()

    assert install("1.1.0", "new") is False
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["package_version"]
        == "1.1.0"
    )


def test_activation_receipt_failure_restores_pending_package_for_retry(signed_mod, monkeypatch):
    root, install = signed_mod
    state = root / ".install-receipts/fixture-mod"
    install("1.0.0", "old")
    install("1.1.0", "new", loaded=True)
    monkeypatch.setattr(receipts, "PROCESS_ID", "restarted-process")
    pending = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    with monkeypatch.context() as faults:
        _fail_publication(faults, state, "receipt")
        with pytest.raises(OSError, match="simulated publication failure"):
            receipts.activate_pending_install("fixture-mod", mods_root=str(root))

    assert (root / "fixture-mod/logic.py").read_text() == "old"
    assert receipts.read_verified_install("fixture-mod", mods_root=str(root)) == pending
    assert receipts.activate_pending_install("fixture-mod", mods_root=str(root)) is True
    assert (root / "fixture-mod/logic.py").read_text() == "new"
    assert (
        receipts.read_verified_install("fixture-mod", mods_root=str(root))["requires_restart"]
        is False
    )


@pytest.mark.parametrize(
    "operation,stop_after,expected",
    [
        ("new", "target", None),
        ("upgrade", "backup", "old"),
        ("upgrade", "receipt", "new"),
        ("activate", "target", "old"),
    ],
)
def test_publication_recovers_after_process_exit(
    signed_mod, tmp_path, operation, stop_after, expected
):
    import os
    import subprocess
    import sys
    import textwrap

    from app.infrastructure.mods import trusted_keys

    root, install = signed_mod
    if operation != "new":
        install("1", "old")
    if operation == "activate":
        install("2", "new", loaded=True)
    source = tmp_path / "new-source"
    source.mkdir()
    manifest = {"id": "fixture-mod", "name": "Fixture", "version": "2"}
    (source / "manifest.json").write_text(json.dumps(manifest))
    (source / "logic.py").write_text("new")
    package = ModPackage(str(source)).create_package(
        str(tmp_path / "new-package"),
        include_signature=True,
        private_key=str(tmp_path / "test-key.pem"),
    )
    public = tmp_path / "public.pem"
    public.write_bytes(
        trusted_keys.load_trusted_public_keys()[0].public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    worker = textwrap.dedent("""
        import json, os, sys
        from pathlib import Path
        from app.infrastructure.mods import install_receipts as installs
        root, source, package = map(Path, sys.argv[1:4])
        op, point = sys.argv[4:]
        state = root / ".install-receipts" / "fixture-mod"
        replace = os.replace
        def crash_after_rename(src, dst):
            replace(src, dst)
            dest = Path(dst)
            if ((point == "target" and dest == root / "fixture-mod")
                or (point == "backup" and dest.parent == state and dest.name.startswith("previous-"))
                or (point == "receipt" and dest == state / "receipt.json")):
                os._exit(91)
        os.replace = crash_after_rename
        if op == "activate":
            installs.activate_pending_install("fixture-mod", mods_root=str(root))
        else:
            installs.install_extracted(mods_root=str(root), extracted_root=str(source),
                manifest=json.loads((source / "manifest.json").read_text()), package_path=str(package),
                verify_signature=True, was_loaded=False, owner_scope="tenant:1")
    """)
    result = subprocess.run(
        [sys.executable, "-c", worker, str(root), str(source), package, operation, stop_after],
        env={**os.environ, "XCAGI_MOD_PUBLIC_KEY": str(public)},
        cwd=Path(__file__).resolve().parents[2],
        timeout=30,
    )
    assert result.returncode == 91
    if stop_after == "backup":
        from app.infrastructure.mods.mod_manager import ModManager

        # The live directory is temporarily absent, so discovery must first recover it.
        assert "fixture-mod" in ModManager(mods_root=str(root)).load_all_mods()
    else:
        receipts.recover_before_discovery(str(root))
    receipts.recover_before_discovery(str(root))
    current = receipts.read_verified_install("fixture-mod", mods_root=str(root))
    active = root / "fixture-mod"
    if expected is None:
        assert not active.exists() and current is None
    else:
        assert (active / "logic.py").read_text() == expected
        assert current["package_version"] == (
            "1" if operation == "upgrade" and stop_after == "backup" else "2"
        )
        assert current["requires_restart"] == (operation == "activate")
    assert not (root / ".install-receipts/fixture-mod/.publishing.json").exists()


@pytest.mark.parametrize("owner", ["", "tenant:1"])
def test_market_install_outside_active_industry(signed_mod, monkeypatch, owner):
    from app.application.mod_store.projection import remote_to_mod_info
    from app.enterprise import mod_entitlements

    root, install = signed_mod
    monkeypatch.setattr(receipts, "_root", lambda _: root)
    monkeypatch.setattr(mod_entitlements, "is_mod_visible_for_enterprise", lambda _: True)
    row = {"id": "fixture-mod", "public_listing": True}

    def installed():
        return remote_to_mod_info(row, {"other-industry"}, base_url=str)["is_installed"]

    assert not installed() and not (root / ".install-receipts").exists()
    install("1", "pass", owner=owner)
    assert installed() == (not owner)
    monkeypatch.setattr(mod_entitlements, "is_mod_visible_for_enterprise", lambda _: False)
    assert not installed()
    monkeypatch.setattr(mod_entitlements, "is_mod_visible_for_enterprise", lambda _: True)
    (root / "fixture-mod/logic.py").write_text("changed")
    assert not installed()
