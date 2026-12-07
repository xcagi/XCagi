"""Owner identity confirmation and revocation on the existing Kellai pairing router."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.application import kellai_binding_app_service as kellai_binding_app


class OwnerContactChallenge(BaseModel):
    run_id: str = Field(min_length=1, max_length=128)
    step_id: str = Field(min_length=1, max_length=128)


class OwnerContactConfirmation(BaseModel):
    challenge_id: str = Field(min_length=12, max_length=128, pattern="^[A-Za-z0-9_-]+$")
    provider_id: int = Field(gt=0, le=2**63 - 1, strict=True)


def register_owner_contact_routes(router: APIRouter, owner_context) -> None:
    @router.post("/owner-contact/challenge")
    def start_owner_challenge(request: Request, body: OwnerContactChallenge):
        from app.application.kellai_owner_contact import begin_owner_contact

        return {
            "success": True,
            "data": begin_owner_contact(
                owner_context(request, mutation=True), body.run_id, body.step_id
            ),
        }


    @router.post("/owner-contact/confirm")
    def verify_owner_challenge(request: Request, body: OwnerContactConfirmation):
        from app.application.kellai_owner_contact import confirm_owner_contact

        return {
            "success": True,
            "data": confirm_owner_contact(
                owner_context(request, mutation=True), body.challenge_id, body.provider_id
            ),
        }


    @router.get("/owner-contact")
    def owner_contact(request: Request):
        return {"success": True, "data": kellai_binding_app.owner_contact_for(owner_context(request))}


    @router.delete("/owner-contact")
    def revoke_owner(request: Request):
        from app.application.kellai_owner_contact import revoke_owner_contact

        revoke_owner_contact(owner_context(request, mutation=True))
        return {"success": True}
