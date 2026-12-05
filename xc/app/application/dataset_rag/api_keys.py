"""Read-only dataset API keys for external knowledge-base clients.

Only a salted PBKDF2 verifier is persisted; the raw key is shown once at
creation. Keys are dataset-scoped and bound to the tenant of the creator, so a
public call can never widen tenant or ACL visibility.
"""

from __future__ import annotations

import builtins
import re
import secrets
from pathlib import Path
from typing import Any

from filelock import FileLock

from app.application.dataset_rag.models import _utc_now_iso
from app.application.dataset_rag.repository import load_dataset_rows, write_dataset_snapshot
from app.utils.security.password_hash import check_password_hash, generate_password_hash

_MAX_KEYS_PER_DATASET = 50
_HASH_METHOD = "pbkdf2:sha256:600000"
_KEY_FORMAT = re.compile(r"kb_([0-9a-f]{16})_[0-9a-f]{48}")


class DatasetApiKeyCapacityError(ValueError):
    """No capacity for another key without removing an active credential."""


class DatasetApiKeyStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = FileLock(path.with_suffix(path.suffix + ".lock"))

    def create(self, *, dataset_id: str, tenant_id: str, label: str = "") -> dict[str, Any]:
        key_id = secrets.token_hex(8)
        raw = f"kb_{key_id}_{secrets.token_hex(24)}"
        row = {
            "token_id": f"key_{key_id}",
            "dataset_id": dataset_id,
            "tenant_id": tenant_id,
            "label": label.strip()[:80],
            "prefix": raw[:11],
            "key_hash": generate_password_hash(raw, method=_HASH_METHOD),
            "created_at": _utc_now_iso(),
            "last_used_at": "",
            "revoked_at": "",
        }
        with self._lock:
            payload = load_dataset_rows(self.path)
            rows = payload.setdefault(dataset_id, [])
            excess = len(rows) + 1 - _MAX_KEYS_PER_DATASET
            if excess > 0:
                reclaimable = [
                    index
                    for index, old in enumerate(rows)
                    if old.get("tenant_id") == tenant_id and old.get("revoked_at")
                ]
                if len(reclaimable) < excess:
                    raise DatasetApiKeyCapacityError(
                        "dataset API key capacity reached; revoke an old key"
                    )
                for index in reversed(reclaimable[:excess]):
                    del rows[index]
            rows.append(row)
            write_dataset_snapshot(self.path, payload)
        return {"key": raw, **self._public(row)}

    def list(self, *, dataset_id: str) -> builtins.list[dict[str, Any]]:
        rows = load_dataset_rows(self.path).get(dataset_id, [])
        return [self._public(row) for row in rows]

    def revoke(self, *, dataset_id: str, token_id: str) -> bool:
        if not self.path.is_file():
            return False
        with self._lock:
            payload = load_dataset_rows(self.path)
            rows = payload.get(dataset_id, [])
            for row in rows:
                if row.get("token_id") == token_id:
                    if not row.get("revoked_at"):
                        row["revoked_at"] = _utc_now_iso()
                        write_dataset_snapshot(self.path, payload)
                    return True
            return False

    def resolve(self, raw_key: str) -> dict[str, Any] | None:
        raw_key = str(raw_key or "")
        match = _KEY_FORMAT.fullmatch(raw_key) if len(raw_key) == 68 else None
        if match is None or not self.path.is_file():
            return None
        token_id = f"key_{match.group(1)}"
        with self._lock:
            payload = load_dataset_rows(self.path)
            for dataset_id, rows in payload.items():
                for row in rows:
                    if row.get("token_id") == token_id and not row.get("revoked_at"):
                        encoded = str(row.get("key_hash") or "")
                        # At most one expensive verification per request. Old candidate
                        # keys without a salted verifier must be reissued by their owner.
                        if not encoded.startswith(f"{_HASH_METHOD}$") or not check_password_hash(
                            encoded, raw_key
                        ):
                            return None
                        row["last_used_at"] = _utc_now_iso()
                        write_dataset_snapshot(self.path, payload)
                        return {
                            "token_id": str(row.get("token_id") or ""),
                            "dataset_id": dataset_id,
                            "tenant_id": str(row.get("tenant_id") or ""),
                        }
        return None

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "token_id": row.get("token_id"),
            "dataset_id": row.get("dataset_id"),
            "label": row.get("label"),
            "prefix": row.get("prefix"),
            "created_at": row.get("created_at"),
            "last_used_at": row.get("last_used_at"),
            "revoked_at": row.get("revoked_at"),
            "requires_reissue": not str(row.get("key_hash") or "").startswith(f"{_HASH_METHOD}$"),
        }
