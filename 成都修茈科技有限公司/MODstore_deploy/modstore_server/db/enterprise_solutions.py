"""An approved solution and its account-bound, single-use desktop invitation."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from modstore_server.db.db_base import Base


class EnterpriseSolution(Base):
    __tablename__ = "enterprise_solutions"

    landing_contact_id: Mapped[int] = mapped_column(
        ForeignKey("landing_contact_submissions.id"), primary_key=True
    )
    work_order_no: Mapped[str] = mapped_column(String(32), unique=True)
    market_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    enterprise_subject_id: Mapped[str] = mapped_column(String(128))
    summary: Mapped[str] = mapped_column(Text)
    delivery_scope: Mapped[str] = mapped_column(Text)
    reception_evidence: Mapped[str] = mapped_column(Text)
    approval_digest: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime] = mapped_column(DateTime)
    authorized_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime)
    code_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    redeemed_at: Mapped[datetime | None] = mapped_column(DateTime)
    workspace_life_id: Mapped[str | None] = mapped_column(String(36))
