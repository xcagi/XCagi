"""Independent acceptance receipts. No request, membership or model can mint one."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

# Release engineering must pin the independent auditor's public key in the
# trusted product build. Neither Mod keys nor a runtime env override are valid.
# No production audit public key has been provisioned in this repository yet.
TRUSTED_INDEPENDENT_AUDIT_KEYS_PEM: tuple[bytes, ...] = ()
SCHEMA = "xcagi.independent-autonomy/v2"
STATUS_SCHEMA = "xcagi.independent-autonomy-status/v1"
MAX_STATUS_VALIDITY = timedelta(minutes=5)
SCOPE_FIELDS = ("tenant_id", "life_id")
MAX_VALIDITY = timedelta(days=30)
MAX_RECEIPT_BYTES = 16_384
BINDING_FIELDS = (
    "source_sha",
    "release_artifact_sha256",
    "deployment_receipt_sha256",
)
HASH_FIELDS = (*BINDING_FIELDS[1:], "manifest_sha256")
PAYLOAD_FIELDS = frozenset(
    (
        "schema", *BINDING_FIELDS, *SCOPE_FIELDS, "manifest_sha256", "auditor_source_sha",
        "ci_run_id", "ci_run_attempt", "level", "issued_at", "expires_at",
    )
)


def _hex(value: Any, length: int) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None


def canonical_payload(payload: dict) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("certificate time must be an ISO timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("certificate time must be timezone-aware")
    return stamp.astimezone(UTC)


def validate_scope(value: Any) -> dict[str, Any]:
    """Use the exact host tenant and canonical persistent UUID4, not session hints."""
    if not isinstance(value, dict):
        raise ValueError("missing independent certificate scope")
    tenant, life = value.get("tenant_id"), value.get("life_id")
    if type(tenant) is not int or tenant <= 0 or not isinstance(life, str):
        raise ValueError("invalid independent certificate scope")
    identifier = UUID(life)
    if identifier.version != 4 or str(identifier) != life:
        raise ValueError("invalid independent certificate life_id")
    return {"tenant_id": tenant, "life_id": life}


def validate_payload(
    payload: Any, *, binding: dict[str, Any], now: datetime
) -> int:
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_FIELDS:
        raise ValueError("invalid independent certificate schema")
    if payload["schema"] != SCHEMA:
        raise ValueError("invalid independent certificate type")
    if not _hex(payload["source_sha"], 40) or not _hex(payload["auditor_source_sha"], 40):
        raise ValueError("invalid source provenance")
    if payload["source_sha"] == payload["auditor_source_sha"]:
        raise ValueError("auditor must be independent of the candidate")
    if not all(_hex(payload[key], 64) for key in HASH_FIELDS):
        raise ValueError("invalid evidence digest")
    if validate_scope(payload) != validate_scope(binding):
        raise ValueError("certificate differs from the current tenant or life")
    if any(payload[key] != binding.get(key) for key in BINDING_FIELDS):
        raise ValueError("certificate differs from the current deployment")
    if any(type(payload[key]) is not int or payload[key] <= 0 for key in ("ci_run_id", "ci_run_attempt")):
        raise ValueError("missing independent collection run identity")
    level = payload["level"]
    if type(level) is not int or not 1 <= level <= 6:
        raise ValueError("invalid certified level")
    issued, expires = _time(payload["issued_at"]), _time(payload["expires_at"])
    if now.tzinfo is None or not issued <= now < expires or expires - issued > MAX_VALIDITY:
        raise ValueError("certificate is not currently valid")
    return level


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate independent receipt field")
        result[key] = value
    return result


def _signed_envelope(raw: bytes) -> tuple[dict, bytes]:
    if not raw or len(raw) > MAX_RECEIPT_BYTES:
        raise ValueError("missing or oversized independent receipt")
    envelope = json.loads(raw, object_pairs_hook=_unique_pairs)
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise ValueError("invalid independent receipt envelope")
    payload = envelope["payload"]
    if not isinstance(payload, dict):
        raise ValueError("invalid independent receipt payload")
    signature = base64.b64decode(envelope["signature"], validate=True)
    if len(signature) != 64:
        raise ValueError("invalid independent receipt signature")
    return payload, signature


def _validate_status(status: dict, raw: bytes, certificate: dict, now: datetime) -> None:
    if set(status) != {"schema", "certificate_sha256", "status", "issued_at", "expires_at"}:
        raise ValueError("invalid independent revocation status")
    if (
        status["schema"] != STATUS_SCHEMA
        or status["certificate_sha256"] != hashlib.sha256(raw).hexdigest()
        or status["status"] != "good"
    ):
        raise ValueError("certificate revoked or revocation status unavailable")
    issued, expires = _time(status["issued_at"]), _time(status["expires_at"])
    if not (
        _time(certificate["issued_at"]) <= issued <= now < expires
        <= _time(certificate["expires_at"])
        and expires - issued <= MAX_STATUS_VALIDITY
    ):
        raise ValueError("independent revocation status is not current")


def verify_certificate(
    raw: bytes, *, binding: dict[str, Any], public_keys: tuple[bytes, ...], now: datetime,
    revocation_raw: bytes | None = None,
) -> int | None:
    """Require a scoped certificate and fresh affirmative status signed by its auditor."""
    if not public_keys or not revocation_raw:
        return None
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    try:
        payload, signature = _signed_envelope(raw)
        level = validate_payload(payload, binding=binding, now=now)
        status, status_signature = _signed_envelope(revocation_raw)
        _validate_status(status, raw, payload, now)
        message, status_message = canonical_payload(payload), canonical_payload(status)
    except (ValueError, TypeError, KeyError, OverflowError, UnicodeError, binascii.Error, RecursionError):
        return None
    for pem in public_keys:
        try:
            key = load_pem_public_key(pem)
            if isinstance(key, Ed25519PublicKey):
                key.verify(signature, message)
                key.verify(status_signature, status_message)
                return level
        except (InvalidSignature, UnsupportedAlgorithm, ValueError, TypeError):
            continue
    return None
