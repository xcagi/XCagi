"""Persistent product identity and distinct autonomy facts; never execution grants."""

from datetime import UTC, datetime
from uuid import uuid4

from pydantic import UUID4, AwareDatetime, BaseModel, ConfigDict, Field

LIFE_IDENTITY_OWNER_PREFIX = "identity:account:"
LIFE_IDENTITY_RESERVED_PREFIX = "identity:"
LIFE_IDENTITY_KEY = "life_identity"
LIFE_IDENTITY_ANCHOR_KEY = "life_id_anchor"


class LifeIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    life_id: UUID4 = Field(default_factory=uuid4)
    owner_user_id: int = Field(gt=0)
    tenant_id: int | None = Field(default=None, gt=0)
    identity_version: int = Field(default=1, ge=1)
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def restore(cls, record: str) -> "LifeIdentity":
        """An existing record must supply its identity, scope and lineage."""
        identity = cls.model_validate_json(record)
        required = {"life_id", "owner_user_id", "tenant_id", "identity_version", "created_at"}
        if not required.issubset(identity.model_fields_set):
            raise ValueError("life_identity_record_incomplete")
        return identity

    def bind(self, owner_user_id: int, tenant_id: int | None) -> "LifeIdentity":
        """A personal owner's enterprise upgrade preserves the original identity."""
        if self.owner_user_id != owner_user_id or self.tenant_id not in (None, tenant_id):
            raise ValueError("life_identity_scope_conflict")
        if self.tenant_id is None and tenant_id is not None:
            return self.model_copy(
                update={"tenant_id": tenant_id, "identity_version": self.identity_version + 1}
            )
        return self


class EnterpriseAutonomyGrant(BaseModel):
    """One immutable owner decision in the host's reserved identity namespace."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    tenant_id: int = Field(gt=0)
    life_id: UUID4
    actor_id: int = Field(gt=0)
    level: int | None = Field(ge=1, le=6)
    previous_level: int | None = Field(ge=1, le=6)
    revision: int = Field(gt=0)
    granted_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


def autonomy_facts(
    *,
    membership: int | None,
    enterprise_active: bool,
    execution_level: int | None,
    verified_level: int | None = None,
    personal: bool = False,
    authorized_level: int | None = None,
    authorization_revoked: bool = False,
) -> dict:
    """Project the live entitlement, selection, owner decision and optional evidence."""
    member_level = membership if type(membership) is int and 1 <= membership <= 6 else None
    entitled = (member_level or 1) if personal else (6 if enterprise_active else 1)
    verified = verified_level if type(verified_level) is int and 1 <= verified_level <= 6 else None
    # Old selections retain only the range admitted by the original certificate gate.
    ceiling = verified if personal or authorized_level is None else authorized_level
    if authorization_revoked:
        ceiling = None
    effective = (
        min(entitled, execution_level, ceiling)
        if execution_level is not None and ceiling is not None
        else None
    )
    reason = None
    if execution_level is not None:
        if execution_level > entitled:
            reason = "membership_level_insufficient" if personal else "enterprise_license_inactive"
        elif ceiling is None or execution_level > ceiling:
            if personal:
                reason = (
                    "independent_certification_missing"
                    if verified is None else "independent_certification_insufficient"
                )
            else:
                reason = "enterprise_authorization_required"
    facts = {
        "subscription_level": member_level,
        "entitled_autonomy_level": entitled,
        "verified_autonomy_level": verified,
        "execution_autonomy_level": execution_level,
        "autonomy_activation": (
            "not_selected" if execution_level is None else "blocked" if reason else "eligible"
        ),
        "autonomy_block_reason": reason,
    }
    if not personal:
        facts.update(authorized_autonomy_level=authorized_level, effective_autonomy_level=effective)
    return facts
