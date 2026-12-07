"""医药与医疗器械：复用宿主行业业务 SDK。"""
from app.mod_sdk.manufacturing_industry import register_industry_manufacturing_routes


from pathlib import Path

from app.mod_sdk.industry_handover import register_handover


def register_fastapi_routes(app, mod_id: str) -> None:
    register_handover(app, mod_id, Path(__file__).resolve().parents[1] / "manifest.json")
    register_industry_manufacturing_routes(app, mod_id)
