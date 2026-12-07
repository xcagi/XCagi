"""Validate the enterprise app's existing approved iOS mappings before dispatch or signing."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys


def _version(value: str, parts: int) -> tuple[int, ...]:
    values = value.split(".") if isinstance(value, str) else []
    if len(values) != parts or any(not re.fullmatch(r"[0-9]+", part) for part in values):
        raise ValueError("invalid version in an approved iOS allocation")
    return tuple(map(int, values))


def _build_number(value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value) or int(value) <= 0:
        raise ValueError("the iOS build number must be a positive decimal integer")
    return int(value)


def _unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("ambiguous duplicate key in the iOS mapping")
        result[name] = value
    return result


def _derived_allocation(version):
    """Derive a stable App Store marketing/build pair from the four-part product version.

    Marketing is the first three components. The build number is a decimal that
    grows whenever any component grows, so every daily candidate gets a unique,
    increasing value without an external allocation table.
    """
    major, minor, patch, revision = version
    if major >= 1000 or minor >= 100 or patch >= 100 or revision >= 100:
        raise ValueError("derived iOS build number needs four-part components below 1000/100/100/100")
    number = major * 1_000_000 + minor * 10_000 + patch * 100 + revision
    return f"{major}.{minor}.{patch}", number


def approved_tuple(product, sha, raw, *, manual=None):
    version = _version(product, 4)
    if not re.fullmatch(r"[a-fA-F0-9]{40}", sha):
        raise ValueError("iOS build needs a frozen source commit")
    mapping = json.loads(raw, object_pairs_hook=_unique_keys) if raw else {}
    if not isinstance(mapping, dict):
        raise ValueError("approved iOS allocations must be an object")
    records = {}
    for name, entry in mapping.items():
        key = _version(name, 4)
        if key in records or not isinstance(entry, dict):
            raise ValueError("ambiguous approved iOS product version")
        marketing = entry.get("marketing_version")
        _version(marketing, 3)
        number = _build_number(entry.get("build_number"))
        source = entry.get("source_sha")
        if source is not None and (not isinstance(source, str) or not re.fullmatch("[a-fA-F0-9]{40}", source)):
            raise ValueError("invalid source commit in approved iOS allocation")
        records[key] = (marketing, number, source)
    current = records.get(version)
    if current and current[2] is not None and current[2].lower() != sha.lower():
        raise ValueError("approved iOS allocation belongs to another source commit")
    if manual is None:
        if current is None:
            marketing, number = _derived_allocation(version)
        else:
            marketing, number = current[:2]
    else:
        marketing, raw_number = manual
        _version(marketing, 3)
        number = _build_number(raw_number)
        if current and (marketing, number) != current[:2]:
            raise ValueError("manual iOS input differs from its approved allocation")
    for other_version, (_, other_number, _) in records.items():
        if ((other_version < version and other_number >= number)
                or (other_version > version and other_number <= number)):
            raise ValueError("iOS build number collides with or reverses an approved allocation")
    return marketing, str(number)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manual", action="store_true")
    options = parser.parse_args()
    manual = None
    if options.manual:
        manual = (os.environ.get("IOS_MARKETING_VERSION", ""), os.environ.get("IOS_BUILD_NUMBER", ""))
    try:
        pair = approved_tuple(os.environ.get("PRODUCT_VERSION", ""), os.environ.get("SOURCE_SHA", ""),
                              os.environ.get("APPROVED_IOS_VERSIONS", ""), manual=manual)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print("\t".join(pair))
    return 0


if __name__ == "__main__":
    sys.exit(main())
