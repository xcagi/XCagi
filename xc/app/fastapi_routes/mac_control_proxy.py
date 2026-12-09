"""Session-authenticated, fixed-path management proxy for Mac control."""

from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response

router = APIRouter()


async def proxy(request: Request, method: str, path: str, body: dict | None = None):
    from app.fastapi_routes.xcmax_admin import _market_admin_proxy

    return await _market_admin_proxy(
        request, method, "/api/admin/mac-control/" + path, json_body=body
    )


@router.get("/admin/mac-control/fleet")
async def fleet(request: Request):
    return await proxy(request, "GET", "fleet")


@router.get("/admin/mac-control/tasks")
async def tasks(request: Request):
    return await proxy(request, "GET", "tasks")


@router.get("/admin/mac-control/task-requests")
async def lookup_task_request(
    request: Request,
    response: Response,
    request_key: str = Query(min_length=8, max_length=128),
):
    response.headers["Cache-Control"] = "private, no-store"
    return await proxy(request, "GET", "task-requests?" + urlencode({"request_key": request_key}))


@router.get("/admin/mac-control/tasks/{task_id}")
async def detail(
    request: Request,
    task_id: str,
    after: int | None = Query(None, ge=0),
    before: int | None = Query(None, ge=1),
    event_limit: int = Query(200, ge=1, le=200),
):
    from urllib.parse import quote

    if after is not None and before is not None:
        raise HTTPException(422, "after 与 before 不能同时指定")
    cursor = {"before": before} if before is not None else {"after": after or 0}
    if event_limit != 200:
        cursor["event_limit"] = event_limit
    return await proxy(request, "GET", "tasks/" + quote(task_id, safe="") + "?" + urlencode(cursor))


@router.post("/admin/mac-control/tasks/{task_id}/cancel")
async def cancel(request: Request, task_id: str):
    from urllib.parse import quote

    return await proxy(request, "POST", "tasks/" + quote(task_id, safe="") + "/cancel", {})


@router.get("/admin/mac-control/facts")
async def facts(request: Request, customer_id: int | None = Query(None, gt=0)):
    suffix = "?" + urlencode({"customer_id": customer_id}) if customer_id else ""
    return await proxy(request, "GET", "facts" + suffix)
