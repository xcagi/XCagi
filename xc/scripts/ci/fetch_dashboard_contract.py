"""Stage the two verified, versioned public dashboard DOM contract files offline."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

CONTRACT_ROOT = Path(__file__).resolve().parents[2] / "delivery" / "dashboard-contract"
FILES = {
    "XCAGI-Full-Pipeline.html": "5fdd6f27a28504dcf30ccdfb7e0817b726c0e064f1adec566e5636a87c95e4fc",
    "docs/xcagi-dashboard/app.js": "f4e84a5ef4eb0abab851bd44f3a61805ae1787933cb113905c415b84f389f9e0",
}


def stage_dashboard_contract(directory: Path) -> None:
    root = CONTRACT_ROOT.resolve(strict=True)
    verified = {}
    for relative, expected in FILES.items():
        path = root / relative
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"missing or non-regular dashboard contract: {relative}")
        with path.open("rb") as source:
            data = source.read(2_000_001)
        if len(data) > 2_000_000 or hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"dashboard release SHA-256 mismatch: {relative}")
        verified[relative] = data

    destination_root = directory.resolve()
    destinations = {relative: destination_root / relative for relative in FILES}
    for relative, destination in destinations.items():
        if destination.resolve() != destination:
            raise ValueError(f"non-regular dashboard destination: {relative}")
    for relative, data in verified.items():
        destination = destinations[relative]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        print(f"{FILES[relative]}  {relative}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    stage_dashboard_contract(parser.parse_args().directory)
