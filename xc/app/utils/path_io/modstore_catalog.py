"""Locate optional employee display metadata from the configured store."""

import os
from pathlib import Path


def candidate_duty_registry_paths() -> list[Path]:
    """duty_employee_registry.json 候选路径（展示元数据补充源）。"""
    root = os.environ.get("MODSTORE_DEPLOY_ROOT", "").strip()
    if not root:
        return []
    catalog = Path(root).expanduser() / "modstore_server" / "catalog_data"
    return [catalog / "duty_employee_registry.json"]
