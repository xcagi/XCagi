"""Package verified common-host archives for backend-only legacy Mac markers."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from time import monotonic, sleep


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
    deadline = monotonic() + 900
    resume = True
    # curl's internal retry rewinds an output file to its initial offset.
    # New bounded invocations must re-read the current partial file length.
    for attempt in range(5):
        if temporary.is_file() and sha256_file(temporary) == digest:
            temporary.replace(archive)
            return
        remaining = deadline - monotonic()
        if remaining < 1:
            raise TimeoutError("Legacy recovery transport budget exhausted")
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
            "0",
            "--connect-timeout",
            "20",
            "--max-time",
            str(min(300, int(remaining))),
            "--write-out",
            "%{http_code}",
        ]
        if resume:
            command.extend(["--continue-at", "-"])
        command.extend(["--output", str(temporary), "--", url])
        try:
            result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
            # curl may report a resumed HTTP 416 as a successful transfer.
            # A mismatched partial is not a complete approved archive.
            if result.stdout.strip() == "416":
                raise subprocess.CalledProcessError(22, command, output="416")
            break
        except subprocess.CalledProcessError as exc:
            status = str(exc.stdout or "").strip()
            if (
                resume
                and temporary.is_file()
                and (exc.returncode == 33 or (exc.returncode == 22 and status == "416"))
            ):
                retain_rejected_download(temporary)
                resume = False
            else:
                retryable = exc.returncode in {5, 6, 7, 18, 28, 52, 55, 56, 92, 95} or (
                    exc.returncode == 22 and status in {"408", "429", "500", "502", "503", "504"}
                )
                if not retryable:
                    raise
            remaining = deadline - monotonic()
            if attempt == 4 or remaining <= 0:
                raise
            sleep(min(2, remaining))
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
        # Byte-identical mirror of the original public xiu-ci.com archive.
        # This transport tag is not the binary's source identity below.
        prepare_archive(
            archive,
            digest,
            f"https://github.com/xcagi/XCagi/releases/download/archive-macos-recovery-5514e649/{name}",
        )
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
