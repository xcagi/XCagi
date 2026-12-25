import io
import json
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from modstore_server.catalog_store import sign_market_archive_bytes
from modstore_server.customer_delivery_package import verify_delivery_package


def _zip_bytes(manifest: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("employee/prompt.txt", "hello")
    return out.getvalue()


def test_sign_market_archive_bytes_signs_and_is_idempotent(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    pem_path = tmp_path / "signing.pem"
    pem_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("MODSTORE_SIGNING_PRIVATE_KEY_PATH", str(pem_path))
    pub_path = tmp_path / "signing.pub.pem"
    pub_path.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    monkeypatch.setenv("XCAGI_MOD_PUBLIC_KEY", str(pub_path))

    raw = _zip_bytes({"id": "8d-report-writer", "version": "1.0.0", "name": "8D 报告员"})
    signed = sign_market_archive_bytes(raw)
    assert signed != raw
    with zipfile.ZipFile(io.BytesIO(signed)) as zf:
        assert "META-INF/signature.json" in zf.namelist()
        assert json.loads(zf.read("manifest.json"))["id"] == "8d-report-writer"
        assert zf.read("employee/prompt.txt") == b"hello"
    info = verify_delivery_package(signed)
    assert info["manifest"]["id"] == "8d-report-writer"

    assert sign_market_archive_bytes(signed) == signed


def test_sign_market_archive_bytes_requires_key(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_SIGNING_PRIVATE_KEY_PATH", str(tmp_path / "missing.pem"))
    monkeypatch.delenv("MODSTORE_SIGNING_PRIVATE_KEY_PEM", raising=False)
    with pytest.raises(ValueError):
        sign_market_archive_bytes(_zip_bytes({"id": "a", "version": "1.0.0"}))
