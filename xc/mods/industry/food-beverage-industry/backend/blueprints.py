"""食品饮料制造：复用宿主行业业务 SDK。"""
from app.mod_sdk.manufacturing_industry import register_industry_manufacturing_routes


def register_fastapi_routes(app, mod_id: str) -> None:
    register_industry_manufacturing_routes(app, mod_id)
