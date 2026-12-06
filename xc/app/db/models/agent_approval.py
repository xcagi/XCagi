"""Durable one-use identities for signed Agent approval grants."""

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.db_base import Base


class AgentApprovalConsumption(Base):
    __tablename__ = "agent_approval_consumptions"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(96), nullable=False)
    step_id: Mapped[str] = mapped_column(String(96), nullable=False)
    consumed_at: Mapped[str] = mapped_column(String(48), nullable=False)


class AgentOwnerApprovalScope(Base):
    """A specific preview can be confirmed once and revoked before dispatch."""

    __tablename__ = "agent_owner_approval_scopes"

    scope_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(96), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(96), nullable=False)
    binding: Mapped[str] = mapped_column(String(64), nullable=False)
    steps_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(96), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False)
    consumed: Mapped[int] = mapped_column(Integer, nullable=False)
