#!/usr/bin/env python3
"""Build the public data consumed by the homepage and pricing page."""
from __future__ import annotations

import argparse
import json
import runpy
import tempfile
from decimal import Decimal
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
PRODUCT = SITE.parent / "xc"
OUTPUT = SITE / "site/data/public-site.json"


def price(cents: int) -> str:
    if type(cents) is not int or cents < 0:
        raise ValueError("expected non-negative integer cents")
    return "¥" + f"{Decimal(cents) / 100:,.2f}".removesuffix(".00")


def public_data() -> dict:
    version = runpy.run_path(str(PRODUCT / "scripts/dev/verify_version_anchors.py"))["canonical_version"]()
    config = PRODUCT / "config"
    source = json.loads((config / "saas_plans.json").read_text(encoding="utf-8"))
    if source["currency"] != "CNY":
        raise ValueError("expected CNY prices")
    plans = [
        {
            "id": plan["id"],
            "amount_display": price(plan["amount_cents"]),
            "quota_display": price(plan["quota_cents"]),
        }
        for plan in source["plans"]
    ]
    terms = source["commercial_terms"]
    campaign = terms["launch_campaign"]
    return {
        "product": {"version": version},
        "cases": json.loads((config / "public_cases.json").read_text(encoding="utf-8"))["cases"],
        "pricing": {
            "all_plans": plans,
            "trial": next(plan for plan in plans if plan["id"] == "saas-trial-30"),
            "commercial_terms": {
                "customization_from_display": price(terms["customization_from_cents"]),
                "launch_campaign": {
                    key: campaign[key] for key in ("enabled", "starts_at", "ends_at", "benefits")
                },
            },
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    body = json.dumps(public_data(), indent=2, ensure_ascii=False) + "\n"
    output = args.output
    if args.check:
        if not output.is_file() or output.read_text(encoding="utf-8") != body:
            raise SystemExit(f"missing or stale {output}")
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as fh:
            temporary = Path(fh.name)
            fh.write(body)
        try:
            temporary.chmod(0o644)
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)
