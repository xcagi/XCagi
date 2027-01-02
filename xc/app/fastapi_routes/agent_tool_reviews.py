"""Employee trials, approved reuse and private product preparation."""

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse

from app.application import agent_tool_lifecycle as service
from app.application.agent_tool_composition import review_composition


def register_reviews(router: APIRouter, actor_from_request, _run, _ok):
    @router.get("/product-candidates")
    def candidates(request: Request) -> JSONResponse:
        from app.application.agent_tool_products import product_candidates

        return _run(lambda: _ok(product_candidates(actor_from_request(request))))


    @router.post("/{tool_id}/product-candidates/prepare")
    def prepare_product(request: Request, tool_id: str, body: dict = Body(default_factory=dict)) -> JSONResponse:
        from app.application.agent_tool_products import prepare_candidate

        return _run(lambda: _ok(prepare_candidate(actor_from_request(request), tool_id, body)))


    @router.get("/{tool_id}/trial/{call_id}")
    def review_trial(request: Request, tool_id: str, call_id: str) -> JSONResponse:
        return _run(lambda: _ok(review_composition(
            actor_from_request(request),tool_id,{"source_call_id":call_id},preview=True)))


    @router.post("/reuse")
    def reuse_tool(request: Request, body: dict = Body(default_factory=dict)) -> JSONResponse:
        return _run(lambda: _ok(service.invoke_tool(actor_from_request(request),"",body,reuse=True)))


    @router.post("/{tool_id}/trial")
    def trial_tool(request: Request, tool_id: str, body: dict = Body(default_factory=dict)) -> JSONResponse:
        return _run(lambda: _ok(service.invoke_tool(actor_from_request(request),tool_id,body,trial=True)))


    @router.post("/{tool_id}/reviewed-composition/approve")
    def approve_composition(request: Request, tool_id: str, body: dict = Body(default_factory=dict)) -> JSONResponse:
        return _run(lambda: _ok(review_composition(actor_from_request(request),tool_id,body)))
