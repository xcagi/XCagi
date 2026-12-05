"""Independent receipt signing, exact deployment binding and host admission tests."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.application import tenant_workspace_prefs as prefs
from app.domain.identity import autonomy_facts
from app.domain.identity import certification as cert
from scripts.dev.autonomy_operating_gate import _issue_certificate

NOW = datetime(2026, 12, 5, 16, tzinfo=UTC)
BINDING = {
    "source_sha": "a" * 40,
    "release_artifact_sha256": "b" * 64,
    "deployment_receipt_sha256": "c" * 64,
}


@pytest.fixture
def issued(tmp_path):
    key = Ed25519PrivateKey.generate()
    private = tmp_path / "auditor.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    report = {
        "source_sha": BINDING["source_sha"],
        "highest_certifiable_level": "L4",
        "levels": {f"L{i}": "PASS" if i <= 4 else "BLOCKED" for i in range(1, 7)},
        "provenance": {
            **BINDING,
            "auditor_source_sha": "d" * 40,
            "manifest_sha256": "e" * 64,
            "ci_run_id": 12,
            "ci_run_attempt": 1,
        },
    }
    raw = _issue_certificate(report, private_key_path=private, now=NOW, valid_hours=24)
    return raw, public, private, report


def test_independent_issuer_and_host_verify_exact_same_receipt(issued):
    raw, public, _, _ = issued
    assert cert.verify_certificate(raw, binding=BINDING, public_keys=(public,), now=NOW) == 4
    facts = autonomy_facts(
        membership=6, enterprise_active=True, execution_level=4, verified_level=4
    )
    assert facts["autonomy_activation"] == "eligible"
    assert facts["verified_autonomy_level"] == 4
    assert facts["autonomy_block_reason"] is None
    above = autonomy_facts(
        membership=6, enterprise_active=True, execution_level=6, verified_level=4
    )
    assert above["autonomy_activation"] == "blocked"
    assert above["autonomy_block_reason"] == "independent_certification_insufficient"
    expired = autonomy_facts(
        membership=6, enterprise_active=False, execution_level=4, verified_level=4
    )
    assert expired["autonomy_block_reason"] == "enterprise_license_inactive"


@pytest.mark.parametrize("field", tuple(BINDING))
def test_other_installation_cannot_reuse_receipt(issued, field):
    raw, public, _, _ = issued
    assert cert.verify_certificate(
        raw, binding={**BINDING, field: "f" * len(BINDING[field])},
        public_keys=(public,), now=NOW,
    ) is None


def test_expired_future_forged_or_untrusted_receipt_is_rejected(issued):
    raw, public, _, _ = issued
    assert cert.verify_certificate(
        raw, binding=BINDING, public_keys=(public,), now=NOW + timedelta(hours=24)
    ) is None
    assert cert.verify_certificate(
        raw, binding=BINDING, public_keys=(public,), now=NOW - timedelta(seconds=1)
    ) is None
    assert cert.verify_certificate(raw, binding=BINDING, public_keys=(), now=NOW) is None
    other = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert cert.verify_certificate(raw, binding=BINDING, public_keys=(other,), now=NOW) is None
    forged = json.loads(raw)
    forged["payload"]["level"] = 6
    assert cert.verify_certificate(
        json.dumps(forged).encode(), binding=BINDING, public_keys=(public,), now=NOW
    ) is None


def test_blocked_gate_cannot_issue_certificate(issued):
    _, _, private, report = issued
    report["levels"]["L3"] = "BLOCKED"
    with pytest.raises(ValueError, match="No independently certifiable level"):
        _issue_certificate(report, private_key_path=private, now=NOW, valid_hours=24)


def test_host_receipt_absence_and_removal_are_fail_closed(issued, tmp_path, monkeypatch):
    from app import build_identity

    raw, public, _, report = issued
    path = tmp_path / "certificate.json"
    # Sign with the real current clock for this host read, not a frozen test date.
    raw = _issue_certificate(
        report, private_key_path=issued[2], now=datetime.now(UTC), valid_hours=24
    )
    monkeypatch.setenv("XCAGI_INDEPENDENT_AUTONOMY_CERTIFICATE_PATH", str(path))
    monkeypatch.setattr(cert, "TRUSTED_INDEPENDENT_AUDIT_KEYS_PEM", (public,))
    monkeypatch.setattr(build_identity, "verified_autonomy_deployment_binding", lambda: BINDING)
    assert prefs._host_verified_autonomy_level() is None
    path.write_bytes(raw)
    assert prefs._host_verified_autonomy_level() == 4
    monkeypatch.setattr(cert, "TRUSTED_INDEPENDENT_AUDIT_KEYS_PEM", ())
    assert prefs._host_verified_autonomy_level() is None
    monkeypatch.setattr(cert, "TRUSTED_INDEPENDENT_AUDIT_KEYS_PEM", (public,))
    path.unlink()
    assert prefs._host_verified_autonomy_level() is None


def test_actual_installed_stamps_and_original_deployment_receipt(tmp_path, monkeypatch):
    from app import build_identity

    monkeypatch.setattr(build_identity, "__file__", str(tmp_path / "app/build_identity.py"))
    monkeypatch.setattr(build_identity, "_local_git_sha", lambda root: "")
    monkeypatch.setattr(build_identity, "verified_source_sha", lambda: BINDING["source_sha"])
    monkeypatch.setattr(build_identity.sys, "frozen", False, raising=False)
    (tmp_path / ".deploy-git-sha").write_text(BINDING["source_sha"])
    (tmp_path / ".deploy-sha256").write_text(BINDING["release_artifact_sha256"])
    with pytest.raises(ValueError, match="deployment identity missing"):
        build_identity.verified_autonomy_deployment_binding()
    receipt = b'{"deployment":"original independent evidence"}'
    (tmp_path / ".deploy-receipt.json").write_bytes(receipt)
    assert build_identity.verified_autonomy_deployment_binding() == {
        **BINDING, "deployment_receipt_sha256": hashlib.sha256(receipt).hexdigest(),
    }
    (tmp_path / ".deploy-identity-pending").touch()
    with pytest.raises(ValueError, match="transaction pending"):
        build_identity.verified_autonomy_deployment_binding()
    (tmp_path / ".deploy-identity-pending").unlink()
    (tmp_path / ".deploy-git-sha").write_text("f" * 40)
    with pytest.raises(ValueError, match="source differs"):
        build_identity.verified_autonomy_deployment_binding()


def test_existing_autonomy_gate_consumes_host_verified_level(monkeypatch):
    monkeypatch.setattr(
        prefs, "workspace_life_identity", lambda actor: {"tenant_id": 93}
    )
    monkeypatch.setattr(prefs, "get_workspace_prefs", lambda *args, **kw: {"level": 6})
    monkeypatch.setattr(
        prefs, "enterprise_autonomy_facts",
        lambda *args: autonomy_facts(
            membership=6, enterprise_active=True, execution_level=6, verified_level=4
        ),
    )
    prefs.enforce_autonomy_for_actor(1, required_level=4)
    with pytest.raises(ValueError, match="independent_certification_insufficient"):
        prefs.enforce_autonomy_for_actor(1, required_level=5)
