"""Fetch and verify the two public release files exercised by the DOM contract."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from urllib.request import urlopen

SITE = "https://xiu-ci.com/xcmax-dashboard/"
FILES = {
    "XCAGI-Full-Pipeline.html": "5fdd6f27a28504dcf30ccdfb7e0817b726c0e064f1adec566e5636a87c95e4fc",
    "docs/xcagi-dashboard/app.js": "f4e84a5ef4eb0abab851bd44f3a61805ae1787933cb113905c415b84f389f9e0",
}


def fetch_public_release(directory: Path) -> None:
    verified = {}
    for relative, expected in FILES.items():
        with urlopen(SITE + relative, timeout=30) as response:
            data = response.read(2_000_001)
        if len(data) > 2_000_000 or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"dashboard release SHA-256 mismatch: {relative}")
        verified[relative] = data

    for relative, data in verified.items():
        destination = directory / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        print(f"{FILES[relative]}  {relative}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    fetch_public_release(parser.parse_args().directory)
