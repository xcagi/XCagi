"""Independent acceptance receipts. No request, membership or model can mint one."""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

# Release engineering must pin the independent auditor's public key in the
# trusted product build. Neither Mod keys nor a runtime env override are valid.
# No production audit public key has been provisioned in this repository yet.
TRUSTED_INDEPENDENT_AUDIT_KEYS_PEM: tuple[bytes, ...] = ()
SCHEMA = "xcagi.independent-autonomy/v1"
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
        "schema", *BINDING_FIELDS, "manifest_sha256", "auditor_source_sha",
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


def validate_payload(
    payload: Any, *, binding: dict[str, str], now: datetime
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


def verify_certificate(
    raw: bytes, *, binding: dict[str, str], public_keys: tuple[bytes, ...], now: datetime
) -> int | None:
    """Verify a receipt against independently provisioned keys and live installation facts."""
    if not public_keys or not raw or len(raw) > MAX_RECEIPT_BYTES:
        return None
    from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    try:
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
            return None
        payload = envelope["payload"]
        level = validate_payload(payload, binding=binding, now=now)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            return None
        message = canonical_payload(payload)
    except (ValueError, TypeError, KeyError, OverflowError, UnicodeError, binascii.Error, RecursionError):
        return None
    for pem in public_keys:
        try:
            key = load_pem_public_key(pem)
            if isinstance(key, Ed25519PublicKey):
                key.verify(signature, message)
                return level
        except (InvalidSignature, UnsupportedAlgorithm, ValueError, TypeError):
            continue
    return None
