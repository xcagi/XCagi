"""Canonical hashing and signature-message helpers for MOD packages."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping


def require_signed_mods() -> bool:
    """Return whether signature verification is fail-closed for this runtime."""
    return os.environ.get("XCAGI_REQUIRE_SIGNED_MODS", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def compute_file_hash(file_path: str, algorithm: str = "sha256") -> str:
    """Calculate a file digest without loading the whole file into memory."""
    hash_func = hashlib.new(algorithm)
    with open(file_path, "rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(8192), b""):
            hash_func.update(chunk)
    return hash_func.hexdigest()


SIGNATURE_EXCLUDE_PREFIXES: tuple[str, ...] = ("META-INF/", "META-INF" + os.sep)


def is_excluded_rel_path(rel_path: str, exclude_prefixes: tuple[str, ...]) -> bool:
    """Return whether a normalized relative path has an excluded prefix."""
    normalized = rel_path.replace(os.sep, "/")
    for prefix in exclude_prefixes:
        normalized_prefix = prefix.replace(os.sep, "/")
        if normalized == normalized_prefix.rstrip("/") or normalized.startswith(normalized_prefix):
            return True
    return False


def build_signed_message(manifest_id: str, version: str, content_hash: str) -> bytes:
    """Bind manifest identity and version to the signed content digest."""
    return f"{manifest_id}:{version}:{content_hash}".encode()


def compute_members_hash(
    members: list[tuple[str, bytes]],
    algorithm: str = "sha256",
    exclude_prefixes: tuple[str, ...] = SIGNATURE_EXCLUDE_PREFIXES,
) -> str:
    """Calculate the canonical digest for in-memory package members."""
    normalized_members: list[tuple[str, bytes]] = []
    for archive_name, content in members:
        relative_path = archive_name.replace(os.sep, "/")
        if is_excluded_rel_path(relative_path, exclude_prefixes):
            continue
        if relative_path.rsplit("/", 1)[-1].startswith("."):
            continue
        normalized_members.append((relative_path, content))

    hash_func = hashlib.new(algorithm)
    for relative_path, content in sorted(normalized_members, key=lambda item: item[0]):
        file_hash = hashlib.new(algorithm)
        file_hash.update(content)
        hash_func.update(f"{relative_path}:{file_hash.hexdigest()}".encode())
    return hash_func.hexdigest()


def compute_directory_hash(
    dir_path: str,
    algorithm: str = "sha256",
    exclude_prefixes: tuple[str, ...] = SIGNATURE_EXCLUDE_PREFIXES,
    *,
    schema_version: int = 1,
) -> str:
    """Hash installed files; v1 preserves old receipts, v2 sorts normalized paths."""
    if type(schema_version) is not int or schema_version not in (1, 2):
        raise ValueError("Unsupported directory hash schema")
    hash_func = hashlib.new(algorithm)
    entries: list[tuple[str, str]] = []
    for root, _, files in os.walk(dir_path):
        for filename in sorted(files):
            if filename.startswith("."):
                continue
            file_path = os.path.join(root, filename)
            relative_path = os.path.relpath(file_path, dir_path)
            if is_excluded_rel_path(relative_path, exclude_prefixes):
                continue
            if schema_version == 2:
                entries.append((relative_path.replace(os.sep, "/"), file_path))
            else:
                file_hash = compute_file_hash(file_path, algorithm)
                hash_func.update(f"{relative_path}:{file_hash}".encode())
    for relative_path, file_path in sorted(entries):
        file_hash = compute_file_hash(file_path, algorithm)
        hash_func.update(f"{relative_path}:{file_hash}".encode())
    return hash_func.hexdigest()


def receipt_directory_hash_matches(dir_path: str, receipt: Mapping[str, object]) -> bool:
    """Verify exactly the recorded format; never retry a mismatch as another schema."""
    version = receipt.get("schema_version", 1)
    expected = receipt.get("content_sha256")
    return (
        type(version) is int
        and version in (1, 2)
        and isinstance(expected, str)
        and bool(expected)
        and compute_directory_hash(dir_path, schema_version=version) == expected
    )
