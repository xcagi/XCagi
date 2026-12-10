"""桌面 QR 配对短期 nonce 存储（进程内 + 可选文件）。

v2: 新增 6 位数字配对码(shortCode)支持，QR 可携带 host/port 作为首次绑定直连兜底。
"""

from __future__ import annotations

import random
import secrets
import threading
import time
from typing import Any

_lock = threading.Lock()
_nonces: dict[str, dict[str, Any]] = {}
# shortCode(6位数字) -> nonce 的反向索引，用于手机输入配对码查询
_short_codes: dict[str, str] = {}


def _gen_short_code() -> str:
    """锁内生成未被占用的 6 位配对码，碰撞耗尽时拒绝签发。"""
    for _ in range(100):
        code = str(random.randint(100_000, 999_999))
        if code not in _short_codes:
            return code
    raise RuntimeError("No unique pairing code available")


def _remove_locked(nonce: str) -> None:
    rec = _nonces.pop(nonce, None)
    if rec is not None:
        code = rec["shortCode"]
        if _short_codes.get(code) == nonce:
            del _short_codes[code]


def _read_locked(nonce: str, now: int, *, consume: bool) -> dict[str, Any] | None:
    rec = _nonces.get(nonce)
    if rec is None:
        return None
    if int(rec.get("exp") or 0) < now:
        _remove_locked(nonce)
        return None
    if consume:
        _remove_locked(nonce)
    return dict(rec)


def issue_pairing_nonce(host: str, port: int, ttl_seconds: int = 300) -> dict[str, Any]:
    """签发配对载荷，同时返回 nonce 和 shortCode。"""
    with _lock:
        now = int(time.time())
        for expired in [key for key, rec in _nonces.items() if rec["exp"] < now]:
            _remove_locked(expired)
        nonce = secrets.token_urlsafe(16)
        if nonce in _nonces:
            raise RuntimeError("Duplicate pairing nonce")
        short_code = _gen_short_code()
        payload = {
            "host": host,
            "port": port,
            "nonce": nonce,
            "shortCode": short_code,
            "exp": now + ttl_seconds,
        }
        _nonces[nonce] = payload
        _short_codes[short_code] = nonce
        return dict(payload)


def consume_pairing_nonce(nonce: str) -> dict[str, Any] | None:
    """消费 nonce（一次性），返回原始 payload 或 None。"""
    with _lock:
        return _read_locked(nonce, int(time.time()), consume=True)


def _by_shortcode(code: str, *, consume: bool) -> dict[str, Any] | None:
    code = code.strip()
    if len(code) != 6 or not code.isdigit():
        return None
    with _lock:
        nonce = _short_codes.get(code)
        if nonce is None:
            return None
        rec = _read_locked(nonce, int(time.time()), consume=consume)
        if rec is None and _short_codes.get(code) == nonce:
            del _short_codes[code]
        return rec


def lookup_by_shortcode(code: str) -> dict[str, Any] | None:
    """通过 6 位配对码查询完整载荷（不消费，仅读取）。用于手机手动输入场景。"""
    return _by_shortcode(code, consume=False)


def consume_by_shortcode(code: str) -> dict[str, Any] | None:
    """通过 6 位配对码直接消费（= lookup + consume 合一）。"""
    return _by_shortcode(code, consume=True)
