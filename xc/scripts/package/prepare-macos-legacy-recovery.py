"""Package verified common-host archives for backend-only legacy Mac markers."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def retain_rejected_download(temporary: Path) -> None:
    rejected = temporary.with_name(temporary.name + ".rejected-" + sha256_file(temporary))
    temporary.replace(rejected)


def prepare_archive(archive: Path, digest: str, url: str) -> None:
    if archive.is_file() and sha256_file(archive) == digest:
        return
    temporary = archive.with_suffix(".download")
    # curl owns transport retries and Range resume; the pinned digest remains
    # the authority even if a remote representation changes during a retry.
    command = [
        "curl",
        "--disable",
        "--fail",
        "--location",
        "--show-error",
        "--silent",
        "--proto-redir",
        "=https",
        "--retry",
        "4",
        "--retry-all-errors",
        "--retry-delay",
        "2",
        "--retry-max-time",
        "900",
        "--connect-timeout",
        "20",
        "--max-time",
        "300",
        "--continue-at",
        "-",
        "--output",
        str(temporary),
        "--",
        url,
    ]
    try:
        subprocess.run(command, check=True)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 33 or not temporary.is_file():
            raise
        # A server may refuse Range. Keep the original prefix, then make one
        # bounded fresh attempt against exactly the same pinned URL.
        retain_rejected_download(temporary)
        start = command.index("--continue-at")
        subprocess.run(command[:start] + command[start + 2 :], check=True)
    if sha256_file(temporary) != digest:
        retain_rejected_download(temporary)
        raise RuntimeError("Legacy recovery archive SHA256 mismatch; rejected download retained")
    temporary.replace(archive)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sku", required=True)
    parser.add_argument("--arch", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    entries = []
    if args.sku == "enterprise" and args.arch == "arm64":
        name = "XCAGI-Enterprise-1.0.0.4-mac-arm64.zip"
        digest = "5514e649ac4add504144595adfaba7d5cf7417283db821b9c69d2472908f7ba8"
        archive = args.out / name
        prepare_archive(archive, digest, f"https://xiu-ci.com/releases/stable/enterprise/{name}")
        entries.append(
            {
                "filename": name,
                "sha256": digest,
                "gitSha": "280225ac77ce0b5f66470d2d7a11ad2844cdad67",
                "version": "1.0.0.4",
                "arch": args.arch,
                "sku": args.sku,
            }
        )
    (args.out / "manifest.json").write_text(
        json.dumps({"entries": entries}, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {"legacy_recovery_archives": len(entries), "architecture": args.arch, "sku": args.sku}
        )
    )


if __name__ == "__main__":
    main()
