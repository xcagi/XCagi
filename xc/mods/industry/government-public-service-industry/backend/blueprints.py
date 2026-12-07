"""政府与公共事业行业工作区入口。"""
from pathlib import Path

from app.mod_sdk.construction_business import register_workspace_routes


def register_fastapi_routes(app, mod_id: str) -> None:
    manifest = Path(__file__).resolve().parents[1] / "manifest.json"
    register_workspace_routes(app, mod_id, manifest, config_key="public_service_workspace")
