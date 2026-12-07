"""Paths supplied by the independent website deployment for integration testing."""

import os
from pathlib import Path


def site_contract_root() -> Path:
    root = os.environ.get("XCAGI_PUBLIC_SITE_CONTRACT_ROOT")
    if not root or not Path(root).is_dir():
        raise AssertionError("Set XCAGI_PUBLIC_SITE_CONTRACT_ROOT to the website contract distribution")
    return Path(root)


def site_deploy_workflow() -> Path:
    source = os.environ.get("XCAGI_SITE_DEPLOY_WORKFLOW")
    if not source or not Path(source).is_file():
        raise AssertionError("Set XCAGI_SITE_DEPLOY_WORKFLOW to the exported corporate deployment workflow")
    return Path(source)


def market_contract_root() -> Path:
    from scripts.dev.modstore_contract import contract_root

    return contract_root()


def market_site_script(name: str) -> Path:
    """Use the selected release package, or the script shipped with this checkout."""
    from scripts.dev.modstore_contract import STORE_RELATIVE_ROOT

    if os.environ.get("XCAGI_MODSTORE_CONTRACT_ROOT") or os.environ.get("MODSTORE_DEPLOY_ROOT"):
        root = market_contract_root()
    else:
        root = Path(__file__).resolve().parents[2] / STORE_RELATIVE_ROOT
    return root / "scripts" / name


def ci_contract_root() -> Path:
    value = os.environ.get("XCAGI_CI_CONTRACT_ROOT")
    if not value or not (Path(value) / ".github/workflows").is_dir():
        raise AssertionError("Set XCAGI_CI_CONTRACT_ROOT to the exported CI controller distribution")
    return Path(value)


def controller_product_prefix(published: Path, source_name: str) -> str:
    """Resolve the generated workflow's header to a real product template in its export."""
    header = published.read_text(encoding="utf-8").splitlines()[0].split(" — ", 1)[0]
    controller = ci_contract_root()
    for prefix in ("xc", "FHD"):
        relative = Path(prefix) / ".github" / "workflows" / source_name
        registered = f"# CI SSOT: generated from {relative.as_posix()}"
        if header == registered and (controller / relative).is_file():
            return prefix
    raise AssertionError(f"{published.name} has no matching source workflow in the controller export")


def contract_workflow(product_root: Path, path: str) -> Path:
    relative = Path(path)
    if relative.parts[0] == "market":
        return market_contract_root().joinpath(*relative.parts[1:])
    if relative.parts[:2] == (".github", "workflows"):
        return ci_contract_root() / relative
    return product_root / relative
