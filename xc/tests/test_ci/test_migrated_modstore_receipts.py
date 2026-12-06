"""Offline contract for the reviewed MODstore archive and receipt components."""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException


@pytest.fixture(autouse=True)
def use_repo_store(monkeypatch):
    repo = Path(__file__).resolve().parents[3]
    store = repo / "成都修茈科技有限公司" / "MODstore_deploy"
    monkeypatch.syspath_prepend(str(store))
    from modstore_server import customer_delivery_receipts

    assert Path(customer_delivery_receipts.__file__).resolve().parent == store / "modstore_server"


def test_archive_matches_published_digest(tmp_path):
    from modstore_server.catalog_archive_integrity import archive_path

    package = tmp_path / "receipt.zip"
    package.write_bytes(b"fixture artifact")
    published = hashlib.sha256(package.read_bytes()).hexdigest()
    assert archive_path(package.name, published, (tmp_path,)) == package
    package.write_bytes(b"changed fixture")
    assert archive_path(package.name, published, (tmp_path,)) is None
    assert archive_path("missing.zip", published, (tmp_path,)) is None


def test_ed25519_delivery_uses_current_host_and_trusted_key(tmp_path, monkeypatch):
    from app.infrastructure.mods.package_signing import sign_members
    from modstore_server.customer_delivery_package import verify_delivery_package

    key = Ed25519PrivateKey.generate()
    private_file = tmp_path / "signing.pem"
    private_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_file = tmp_path / "trusted.pem"
    public_file.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    manifest = {"id": "receipt-fixture", "version": "1.0"}
    members = [("manifest.json", json.dumps(manifest).encode()), ("payload.txt", b"test bytes")]
    signature = sign_members(members, manifest, private_file)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
        archive.writestr("META-INF/signature.json", signature)

    raw = stream.getvalue()
    monkeypatch.setenv("XCAGI_MOD_PUBLIC_KEY", str(public_file))
    verified = verify_delivery_package(raw)
    assert verified["manifest"] == manifest
    assert verified["package_sha256"] == hashlib.sha256(raw).hexdigest()
    assert verified["files_sha256"]["payload.txt"] == hashlib.sha256(b"test bytes").hexdigest()
    monkeypatch.delenv("XCAGI_MOD_PUBLIC_KEY")
    with pytest.raises(ValueError):
        verify_delivery_package(raw)


def test_receipts_bind_owner_artifact_and_release_evidence(monkeypatch):
    from modstore_server import customer_delivery_receipts as receipts

    ticket = SimpleNamespace(user_id=1)
    digest = hashlib.sha256(b"fixture bytes").hexdigest()
    runtime_digest = hashlib.sha256(b"fixture runtime bytes").hexdigest()
    artifact = {"kind": "mod", "id": "receipt-fixture", "version": "1.0", "package_sha256": digest}
    grant = {
        **artifact,
        "owner_user_id": 1,
        "generation": "v1",
        "token": secrets.token_urlsafe(24),
        "verification_case_id": "case-1",
        "runtime_files_sha256": runtime_digest,
    }
    evidence = {
        "delivery_generation": "v1",
        "delivery_artifacts": [artifact],
        "download_grants": [grant],
    }
    install = {
        "receipt_id": "install-1",
        "client_instance_id": "fixture-client",
        "installed_version": "1.0",
        "package_sha256": digest,
        "artifact_kind": "mod",
        "artifact_id": "receipt-fixture",
        "receipt_token": grant["token"],
    }
    with pytest.raises(HTTPException) as denied:
        receipts.record_receipt(ticket, evidence, install, owner_id=2)
    assert denied.value.status_code == 403

    first = receipts.record_receipt(ticket, evidence, install, owner_id=1)
    assert first["record"]["stage"] == "installed"
    assert receipts.record_receipt(ticket, evidence, install, owner_id=1)["replayed"]
    with pytest.raises(HTTPException) as conflict:
        receipts.record_receipt(
            ticket, evidence, {**install, "installed_version": "2.0"}, owner_id=1
        )
    assert conflict.value.status_code == 409

    probe = {
        "case_id": "case-1",
        "passed": True,
        "observations": {"status": "ready"},
        "observed_at": "fixture",
    }
    running = {
        **install,
        "stage": "running",
        "receipt_id": "run-1",
        "host_sha": "1" * 40,
        "runtime_files_sha256": runtime_digest,
        "business_verification": {**probe, "evidence_sha256": receipts.canonical_sha256(probe)},
    }
    monkeypatch.setitem(sys.modules, "modstore_server.customer_issue_release_provenance", None)
    unresolved = receipts.record_receipt(ticket, evidence, running, owner_id=1)
    assert unresolved["record"]["verified"] is False
    assert unresolved["record"]["blocker"] == "host_release_provenance_unverified"
    assert not receipts.all_artifacts_running(ticket, evidence)
