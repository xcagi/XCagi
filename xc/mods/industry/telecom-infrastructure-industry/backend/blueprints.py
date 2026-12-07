"""通信与数字基础设施工作区入口。"""
from pathlib import Path

from app.mod_sdk.technology_workspace import register_workspace_routes


def register_fastapi_routes(app, mod_id: str) -> None:
    register_workspace_routes(app, mod_id, Path(__file__).resolve().parents[1] / "config" / "business.json")
