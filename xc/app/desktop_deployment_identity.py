"""Bind a managed desktop installation to its independently audited deployment receipt."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from app.desktop_installation_tree import installation_tree_sha256

_MAX_BYTES = 16_384
_MAC_RECEIPT = Path("/Library/Preferences/com.xcagi.deployment-receipt.json")


def _managed_installation() -> tuple[bytes, str]:
    if sys.platform == "win32":
        import winreg

        access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\XCAGI\Deployment", 0, access) as key:
            raw, kind = winreg.QueryValueEx(key, "InstallationReceipt")
        if kind != winreg.REG_BINARY or len(raw) > _MAX_BYTES:
            raise ValueError("Managed Windows deployment receipt invalid")
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, access
        ) as key:
            machine, kind = winreg.QueryValueEx(key, "MachineGuid")
        if kind != winreg.REG_SZ:
            raise ValueError("Windows machine identity unavailable")
    elif sys.platform == "darwin":
        for path in _MAC_RECEIPT.parents:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ValueError("Managed deployment directory is untrusted")
        fd = os.open(_MAC_RECEIPT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise ValueError("Managed deployment receipt is untrusted")
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("Managed deployment receipt too large")
        try:
            listing = subprocess.run(
                ["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOPlatformExpertDevice"],
                capture_output=True, timeout=2, check=True,
            )
            machine = plistlib.loads(listing.stdout)[0]["IOPlatformUUID"]
        except (subprocess.SubprocessError, plistlib.InvalidFileException, IndexError, KeyError) as exc:
            raise ValueError("macOS machine identity unavailable") from exc
    else:
        raise ValueError("Unsupported managed desktop platform")
    return raw, str(UUID(str(machine)))


def verified_desktop_deployment_binding(source_sha: str) -> dict[str, str]:
    raw, machine = _managed_installation()
    receipt = json.loads(raw)
    binary = Path(sys.executable).resolve(strict=True)
    if not isinstance(receipt, dict) or (
        receipt.get("schema") != "xcagi.deployment/managed-desktop-v2"
        or receipt.get("status") != "installed"
        or receipt.get("platform") != sys.platform
        or receipt.get("source_sha") != source_sha
        or receipt.get("backend_path") != str(binary)
        or receipt.get("machine_sha256") != hashlib.sha256(machine.encode("ascii")).hexdigest()
        or not re.fullmatch(r"[0-9a-f]{64}", str(receipt.get("release_artifact_sha256") or ""))
    ):
        raise ValueError("Desktop deployment receipt differs from this installation")
    expected_tree = receipt.get("installation_tree_sha256")
    if not isinstance(expected_tree, str) or not re.fullmatch("[0-9a-f]{64}", expected_tree):
        raise ValueError("Desktop installation tree digest missing")
    backend_identity = (
        receipt.get("backend_volume_id"),
        receipt.get("backend_file_id"),
        receipt.get("backend_sha256"),
    )
    if (
        installation_tree_sha256(binary, sys.platform, expected_backend=backend_identity)
        != expected_tree
    ):
        raise ValueError("Desktop installation tree differs from managed receipt")
    return {
        "source_sha": source_sha,
        "release_artifact_sha256": receipt["release_artifact_sha256"],
        "deployment_receipt_sha256": hashlib.sha256(raw).hexdigest(),
    }
