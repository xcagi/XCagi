"""Process role shared by host startup, identity and task admission."""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path


def passive_node_enabled() -> bool:
    """Return true for application peers that must not run singleton workers."""
    return os.environ.get("XCAGI_PASSIVE_NODE", "0").strip().lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


@cache
def _company_platform_release() -> bool:
    """Read the deployment role baked into the official FHD API artifact."""
    from app.build_identity import _identity_file

    # Development trees, private hosts and Electron packages are separate
    # delivery paths. Request fields and process-wide production mode say
    # nothing about which company's life this installation owns.
    return (
        _identity_file(Path(__file__).resolve().parents[1]).get("host_role") == "company_platform"
    )


def company_platform_host() -> bool:
    if not _company_platform_release():
        return False
    if os.environ.get("XCAGI_OWNED_SOURCE_PROFILE") == "guarded-host-v1":
        from app.desktop_runtime import database_generation_registry as registry

        # The dedicated private catalog is valid only after physical host DB,
        # enrollment and lease authority have been verified by the factory.
        try:
            registry.require_owned_source_profile()
        except (ValueError, OSError, RuntimeError):
            pass
        else:
            return False
    return True
