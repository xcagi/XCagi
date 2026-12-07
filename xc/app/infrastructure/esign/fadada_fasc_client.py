"""FASC 5.x callback authentication and decoding for an existing signing task."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from typing import Any

SIGNED_HEADERS = (
    "X-FASC-App-Id",
    "X-FASC-Sign-Type",
    "X-FASC-Timestamp",
    "X-FASC-Nonce",
    "X-FASC-Event",
)


def verify_fadada_callback_signature(headers: dict[str, str], biz_content: str) -> bool:
    """Verify the exact decoded form value with the publisher's two-stage HMAC."""
    app_id = os.getenv("FADADA_APP_ID", "").strip()
    secret = os.getenv("FADADA_APP_SECRET", "")
    if os.getenv("ESIGN_PROVIDER", "").strip().lower() != "fadada" or not app_id or not secret:
        raise NotImplementedError("未配置法大大回调核验凭据")

    headers = {key.lower(): value for key, value in headers.items()}
    fields = {key: headers.get(key.lower(), "") for key in SIGNED_HEADERS}
    signature = headers.get("x-fasc-sign", "")
    if (
        fields["X-FASC-App-Id"] != app_id
        or fields["X-FASC-Sign-Type"] != "HMAC-SHA256"
        or not all(value.strip() for value in fields.values())
        or not biz_content.strip()
        or not re.fullmatch(r"[0-9a-f]{64}", signature)
    ):
        return False

    fields["bizContent"] = biz_content
    canonical = "&".join(f"{key}={fields[key]}" for key in sorted(fields))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    key = hmac.digest(secret.encode(), fields["X-FASC-Timestamp"].encode(), "sha256")
    expected = hmac.new(key, digest.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("回调包含重复字段")
        result[key] = value
    return result


def parse_fadada_callback_biz(biz_content: str) -> dict[str, Any]:
    try:
        biz = json.loads(biz_content, object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError("无效回调") from exc
    if not isinstance(biz, dict):
        raise ValueError("无效回调")
    return biz
