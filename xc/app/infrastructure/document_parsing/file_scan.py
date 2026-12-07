"""Local pre-parse admission for administrator-selected knowledge datasets."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from app.infrastructure.document_parsing.native import MAX_SOURCE_BYTES
from app.utils.logging.audit_logger import audit_log

POLICY = "local-clamav-v1"


class FileScanBlocked(ValueError):
    def __init__(self, receipt: dict):
        super().__init__("知识文件安全检查未放行")
        self.receipt = receipt


def _required(tenant: str, dataset: str) -> bool:
    raw = os.environ.get("XCAGI_KNOWLEDGE_SCAN_SCOPES", "")
    if not raw:
        return False
    scopes = json.loads(raw)
    if not isinstance(scopes, dict) or not all(
        key and isinstance(values, list) and all(isinstance(v, str) and v for v in values)
        for key, values in scopes.items()
    ):
        raise ValueError("invalid scan configuration")
    return dataset in scopes.get(tenant, [])


def _scan(path: Path) -> tuple[str, str]:
    executable = Path(os.environ.get("XCAGI_KNOWLEDGE_CLAMSCAN", ""))
    if not executable.is_absolute() or not executable.is_file():
        return "unavailable", ""
    command = [str(executable)]
    database = os.environ.get("XCAGI_KNOWLEDGE_CLAMAV_DB_DIRECTORY")
    if database:
        if not Path(database).is_absolute() or not Path(database).is_dir():
            return "unavailable", ""
        command.append(f"--database={database}")
    scanner = ""
    try:
        version = subprocess.run([*command, "--version"], capture_output=True, timeout=5)
        # A bare engine version gives no identity for the installed signatures.
        identity = re.match(rb"^ClamAV ([0-9]+(?:\.[0-9]+){1,3})/([0-9]+)/", version.stdout)
        if version.returncode or not identity:
            return "unavailable", ""
        scanner = identity[0].decode("ascii").rstrip("/")
        run = subprocess.run(
            [
                *command,
                "--fail-if-cvd-older-than=7",
                "--no-summary",
                "--stdout",
                "--alert-encrypted=yes",
                "--alert-exceeds-max=yes",
                "--alert-broken=yes",
                str(path),
            ],
            capture_output=True,
            timeout=30,
        )
        after = subprocess.run([*command, "--version"], capture_output=True, timeout=5)
        if after.returncode or after.stdout != version.stdout:
            return "unavailable", ""
    except subprocess.TimeoutExpired:
        return "timeout", scanner
    except OSError:
        return "unavailable", ""
    if run.returncode == 1:
        return "detected", scanner
    if run.returncode or run.stderr.strip() or run.stdout.strip() != os.fsencode(path) + b": OK":
        return "unscannable", scanner
    return "clean", scanner


def _identity(path: Path):
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def admit_file(path: Path, *, tenant: str, dataset: str):
    """Yield only the private bytes admitted for this attempt, or the unscanned original."""
    receipt = {"policy": POLICY, "tenant_id": tenant, "dataset_id": dataset}

    def record(status, *, scanner=""):
        receipt.pop("audit_id", None)
        receipt.update(status=status, scanner=scanner)
        receipt["audit_id"] = audit_log(
            "knowledge.file_scan", details=dict(receipt), success=status == "clean"
        )
        if status != "clean" or receipt["audit_id"] is None:
            if status == "clean":
                receipt["status"] = "audit_unavailable"
            raise FileScanBlocked(receipt.copy())

    try:
        enabled = _required(tenant, dataset)
    except (ValueError, RecursionError):
        record("invalid_policy")
    if not enabled:
        yield path, {"status": "not_scanned"}
        return
    try:
        if path.resolve(strict=True) != path:
            record("source_changed")
        original = _identity(path)
        if not stat.S_ISREG(path.lstat().st_mode) or not 0 < original[2] <= MAX_SOURCE_BYTES:
            record("unscannable")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(path, flags), "rb") as handle:
            opened = os.fstat(handle.fileno())
            if (opened.st_dev, opened.st_ino) != original[:2] or not stat.S_ISREG(opened.st_mode):
                record("source_changed")
            raw = handle.read(MAX_SOURCE_BYTES + 1)
        if len(raw) != original[2] or _identity(path) != original:
            record("source_changed")
    except OSError:
        record("source_unavailable")
    digest = hashlib.sha256(raw).hexdigest()
    receipt["sha256"] = digest
    # Files staged by multipart or S3 are named by their original byte digest.
    if (
        path.parent.parent.name == "knowledge"
        and path.parent.parent.parent.name == "capability-inputs"
        and digest != path.stem
    ):
        record("source_changed")
    with tempfile.TemporaryDirectory(prefix="xcagi-knowledge-") as tmp:
        snapshot = Path(tmp) / ("source" + path.suffix)
        snapshot.write_bytes(raw)
        del raw
        frozen = _identity(snapshot)
        status, scanner = _scan(snapshot)

        def check_source():
            try:
                if (
                    path.resolve(strict=True) == path
                    and _identity(path) == original
                    and _identity(snapshot) == frozen
                ):
                    return
            except OSError:
                pass
            record("source_changed", scanner=scanner)

        check_source()
        record(status, scanner=scanner)
        yield snapshot, receipt.copy()
        check_source()
