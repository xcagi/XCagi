"""涂料行业包的成品交接与状态入口。"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.mod_sdk.industry_handover import register_handover

logger = logging.getLogger(__name__)


def register_fastapi_routes(app, mod_id: str) -> None:
    register_handover(app, mod_id, Path(__file__).resolve().parents[1] / "manifest.json")
    router = APIRouter()

    @router.get("/status")
    async def status():
        return JSONResponse(
            {
                "success": True,
                "mod_id": mod_id,
                "message": "coating-industry batch handover available",
            }
        )

    app.include_router(router, prefix=f"/api/mods/{mod_id}")
    app.include_router(router, prefix=f"/api/mod/{mod_id}")
    logger.info("Mod %s FastAPI routes registered", mod_id)


def mod_init():
    logger.info("Mod coating-industry initialized")
