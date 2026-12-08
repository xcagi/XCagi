"""Download one authenticated release archive range into its original staging directory."""

import os
import subprocess
import sys
import time
from email.parser import BytesHeaderParser
from pathlib import Path


def final_response(headers):
    # curl reports all redirects and may also report a proxy handshake.
    blocks = headers.replace(b"\r\n", b"\n").split(b"\n\n")
    for block in reversed(blocks):
        status, _, fields = block.partition(b"\n")
        if status.startswith(b"HTTP/"):
            parts = status.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]), BytesHeaderParser().parsebytes(fields)
    return 0, {}


def download(start, end, index, size, part):
    import resource

    if not 0 <= start <= end < size or index < 0:
        raise ValueError("invalid artifact range")
    expected = end - start + 1
    partial = part.with_suffix(".partial")

    def limit_file_size():
        # On older relay curl versions --max-filesize alone cannot bound a
        # chunked response. The child may never write more than this range.
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        cap = min(value for value in (expected, soft, hard) if value != resource.RLIM_INFINITY)
        resource.setrlimit(resource.RLIMIT_FSIZE, (cap, cap))

    command = [
        "curl",
        "--disable",
        "--silent",
        "--show-error",
        "--fail",
        "--location",
        "--connect-timeout",
        "20",
        "--max-time",
        "900",
        "--max-filesize",
        str(expected),
        "--header",
        "@-",
        "--header",
        "Accept: application/vnd.github+json",
        "--range",
        f"{start}-{end}",
        "--dump-header",
        "-",
        "--output",
        str(partial),
        os.environ["RANGE_URL"],
    ]
    auth = ("Authorization: Bearer " + os.environ["RANGE_TOKEN"] + "\n").encode()
    try:
        for attempt in range(9):
            partial.unlink(missing_ok=True)
            result = subprocess.run(
                command, input=auth, stdout=subprocess.PIPE, preexec_fn=limit_file_size
            )
            status, headers = final_response(result.stdout)
            if result.returncode == 0:
                ranges = headers.get_all("Content-Range", []) if status else []
                correct = status == 206 and ranges == [f"bytes {start}-{end}/{size}"]
                whole = status == 200 and start == 0 and expected == size and not ranges
                if not (correct or whole) or partial.stat().st_size != expected:
                    raise ValueError(
                        f"artifact part {index}: response does not match requested range"
                    )
                partial.replace(part)
                return
            transient = result.returncode in {5, 6, 7, 18, 28, 35, 52, 55, 56, 92} or (
                result.returncode == 22 and status in {408, 429, 500, 502, 503, 504}
            )
            if not transient or attempt == 8:
                raise ValueError(f"artifact part {index}: curl {result.returncode}, HTTP {status}")
            time.sleep(2)
    finally:
        partial.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        start, end, index = map(int, sys.argv[1:])
        part = Path(os.environ["RANGE_PARTS"]) / f"part{index:04d}"
        download(start, end, index, int(os.environ["RANGE_SIZE"]), part)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(255)  # xargs stops admitting further parts of the failed archive.
