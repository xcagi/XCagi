"""Host-owned, tenant-bound autonomy decisions and their append-only history."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import UserPreference
from app.domain.identity import (
    LIFE_IDENTITY_ANCHOR_KEY,
    LIFE_IDENTITY_KEY,
    LIFE_IDENTITY_OWNER_PREFIX,
    EnterpriseAutonomyGrant,
    LifeIdentity,
)
from app.infrastructure.billing.saas_plans import plan_by_id


class WorkspaceAutonomyAuthorizationError(ValueError):
    """The live session or software entitlement does not authorize this decision."""


def enterprise_entitlement_active(license_state: dict) -> bool:
    plan = plan_by_id(str(license_state.get("plan_id") or "")) or {}
    return license_state.get("active") is True and (
        license_state.get("reason") == "trial"
        or (
            license_state.get("reason") == "paid_plan"
            and plan.get("license_type") in {"permanent", "trial"}
        )
    )


def _grant_owner(tenant_id: int) -> str:
    return f"identity:autonomy:tenant:{tenant_id}"


def latest_enterprise_grant(db, tenant_id: int) -> EnterpriseAutonomyGrant | None:
    """The latest inserted decision is authoritative, including a downgrade."""
    row = db.scalar(
        select(UserPreference)
        .where(UserPreference.user_id == _grant_owner(tenant_id))
        .order_by(UserPreference.id.desc())
        .limit(1)
    )
    if row is None:
        return None
    grant = EnterpriseAutonomyGrant.model_validate_json(row.preference_value)
    if grant.tenant_id != tenant_id or str(grant.revision) != row.preference_key:
        raise ValueError("enterprise_autonomy_grant_invalid")
    return grant


def direct_grant_session(db, actor_id: int, tenant_id: int, credential: str, *, lock=False) -> bool:
    """Only an owner's own live host session may grant or revoke autonomy."""
    from app.db.models.user import Session as UserSession
    from app.infrastructure.session.session_manager import session_has_expired
    from app.security.web_jwt import verify_web_jwt, web_jwt_auth_enabled

    sid = credential
    if credential.count(".") == 2 and web_jwt_auth_enabled():
        payload = verify_web_jwt(credential)
        if not payload or payload.get("typ") != "access" or payload.get("user_id") != actor_id:
            return False
        sid = payload.get("session_id")
    query = select(UserSession).where(
        UserSession.session_id == sid, UserSession.user_id == actor_id
    )
    row = db.scalar(query.with_for_update() if lock else query)
    return bool(
        row is not None
        and row.tenant_id in (None, tenant_id)
        and row.account_kind != "admin"
        and not row.market_is_admin
        and row.impersonating_market_user_id is None
        and not row.impersonating_username
        and not session_has_expired(db, row)
    )


def record_enterprise_grant(
    db,
    *,
    actor_id: int,
    tenant_id: int,
    life_id: str,
    level: int | None,
    revision: int,
    session_id: str,
) -> None:
    """Append under the caller's workspace, account and tenant locks."""
    from app.application.tenant_subscription_app_service import subscription_status_in_session
    from app.application.tenant_workspace_prefs import WorkspacePrefsScopeConflict

    if not direct_grant_session(db, actor_id, tenant_id, session_id, lock=True):
        raise WorkspaceAutonomyAuthorizationError("enterprise_owner_session_required")
    account_rows = select(UserPreference.preference_value).where(
        UserPreference.user_id == f"{LIFE_IDENTITY_OWNER_PREFIX}{actor_id}"
    )
    raw = db.scalar(account_rows.where(UserPreference.preference_key == LIFE_IDENTITY_KEY))
    identity = LifeIdentity.restore(raw) if raw is not None else None
    anchor = db.scalar(
        account_rows.where(UserPreference.preference_key == LIFE_IDENTITY_ANCHOR_KEY)
    )
    tenant_owner = db.scalar(
        select(UserPreference.preference_value).where(
            UserPreference.user_id == f"identity:tenant:{tenant_id}",
            UserPreference.preference_key == "life_owner",
        )
    )
    if (
        identity is None
        or str(identity.life_id) != life_id
        or identity.owner_user_id != actor_id
        or identity.tenant_id != tenant_id
        or anchor != life_id
        or tenant_owner != str(actor_id)
    ):
        raise WorkspacePrefsScopeConflict("workspace_life_identity_changed")
    if (
        level is not None and level > 1
        and not enterprise_entitlement_active(subscription_status_in_session(db, actor_id))
    ):
        raise WorkspaceAutonomyAuthorizationError("enterprise_license_inactive")
    previous = latest_enterprise_grant(db, tenant_id)
    grant = EnterpriseAutonomyGrant(
        tenant_id=tenant_id,
        actor_id=actor_id,
        life_id=identity.life_id,
        level=level,
        previous_level=previous.level if previous else None,
        revision=revision,
    )
    db.add(
        UserPreference(
            user_id=_grant_owner(tenant_id),
            preference_key=str(revision),
            preference_value=grant.model_dump_json(),
        )
    )
