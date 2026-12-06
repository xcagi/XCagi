"""Resolve the operator-selected store package used by cross-service verification."""

import os
from pathlib import Path


def contract_root() -> Path:
    configured = os.environ.get("XCAGI_MODSTORE_CONTRACT_ROOT") or os.environ.get(
        "MODSTORE_DEPLOY_ROOT"
    )
    if not configured:
        raise ValueError(
            "Set XCAGI_MODSTORE_CONTRACT_ROOT or MODSTORE_DEPLOY_ROOT to the store package"
        )
    root = Path(configured).expanduser().resolve()
    if not (root / "modstore_server").is_dir():
        raise ValueError(f"Missing modstore_server in configured package: {root}")
    return root
