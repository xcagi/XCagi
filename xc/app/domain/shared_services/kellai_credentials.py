"""Store outbound Kellai grants in the OS credential manager."""

from __future__ import annotations

import hashlib
import secrets
import sys

_SERVICE = "com.xcagi.fhd.kellai"


class KellaiCredentialError(RuntimeError):
    pass


try:
    from keyring.errors import KeyringError
except ImportError:
    _STORE_ERRORS = (OSError, RuntimeError, ImportError)
else:
    _STORE_ERRORS = (OSError, RuntimeError, ImportError, KeyringError)


def _backend():
    # Select the native backend explicitly. A user-installed plaintext fallback
    # is unsuitable for a replayable provider token.
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        from keyring.backends.SecretService import Keyring
    return Keyring()


def reference(connection_id: str) -> str:
    return hashlib.sha256(connection_id.encode()).hexdigest()


def put(ref: str, value: str) -> None:
    try:
        backend = _backend()
        backend.set_password(_SERVICE, ref, value)
        if not secrets.compare_digest(
            (backend.get_password(_SERVICE, ref) or "").encode(), value.encode()
        ):
            raise KellaiCredentialError("系统凭据存储未确认写入")
    except _STORE_ERRORS:
        raise KellaiCredentialError("客来来系统凭据存储未确认写入") from None


def get(ref: str) -> str:
    try:
        value = _backend().get_password(_SERVICE, ref)
    except _STORE_ERRORS:
        value = None
    if not value:
        raise KellaiCredentialError("客来来系统凭据不可用")
    return value


def delete(ref: str) -> None:
    try:
        backend = _backend()
        if backend.get_password(_SERVICE, ref) is not None:
            backend.delete_password(_SERVICE, ref)
        if backend.get_password(_SERVICE, ref) is not None:
            raise KellaiCredentialError("系统凭据仍存在")
    except _STORE_ERRORS:
        raise KellaiCredentialError("系统凭据清除尚未确认") from None
