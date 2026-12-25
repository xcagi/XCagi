"""AI 员工制作模块后端：提供能力探测，制作接口经宿主市场代理访问修茈市场。"""

from fastapi import APIRouter


def register_fastapi_routes(app, mod_id):
    router = APIRouter(prefix=f"/api/mod/{mod_id}")

    @router.get("/status")
    def status():
        return {
            "success": True,
            "data": {"mod_id": mod_id, "capability": "employee_maker"},
        }

    app.include_router(router)


def mod_init():
    pass
