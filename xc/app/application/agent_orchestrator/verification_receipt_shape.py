"""Shared shape for independent action readback evidence."""

from typing import Any


def _report(status: str, code: str, source: str, **evidence: Any) -> dict[str, Any]:
    return {
        "status": status,
        "code": code,
        "checks": [
            {
                "check_id": source,
                "status": {"verified": "passed", "failed": "failed"}.get(status, "unavailable"),
                "source": source,
                "evidence": evidence,
            }
        ],
    }
