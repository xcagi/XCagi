from pathlib import Path

from app.mod_sdk.industry_handover import register_handover


def register_fastapi_routes(app, mod_id: str) -> None:
    register_handover(app, mod_id, Path(__file__).resolve().parents[1] / "manifest.json")
