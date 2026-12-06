"""Import the installed store ledger, or the deployment selected by the operator."""

import os
import sys
from importlib import import_module
from pathlib import Path


def load_evolution_ledger():
    configured = os.environ.get("MODSTORE_DEPLOY_ROOT", "").strip()
    root = str(Path(configured).expanduser().resolve()) if configured else None
    if root is not None:
        if not (Path(root) / "modstore_server").is_dir():
            raise RuntimeError(
                "MODSTORE_DEPLOY_ROOT must contain the deployed modstore_server package"
            )
        sys.path.insert(0, root)
    try:
        ledger = import_module("modstore_server.evolution_ledger")
    except ModuleNotFoundError as exc:
        if exc.name not in {"modstore_server", "modstore_server.evolution_ledger"}:
            raise
        raise RuntimeError(
            "Install modstore_server or set MODSTORE_DEPLOY_ROOT to the store deployment"
        ) from exc
    finally:
        if root is not None:
            sys.path.remove(root)
    if root is not None and not Path(ledger.__file__).resolve().is_relative_to(Path(root)):
        raise RuntimeError("Loaded evolution ledger differs from MODSTORE_DEPLOY_ROOT")
    return ledger
