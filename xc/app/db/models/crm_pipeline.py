"""Sales CRM records. Customer references point to the ERP purchasing-unit master."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.db.db_base import Base
from app.db.mixins import IntegerPrimaryKeyMixin, TenantScopedMixin, TimestampMixin


class PipelineRecord(IntegerPrimaryKeyMixin, TimestampMixin, TenantScopedMixin, Base):
    __abstract__ = True
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class EditablePipelineRecord(PipelineRecord):
    __abstract__ = True
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    @declared_attr.directive
    def __mapper_args__(cls):
        return {"version_id_col": cls.version}


class CrmContact(EditablePipelineRecord):
    __tablename__ = "crm_contacts"
    customer_id: Mapped[int] = mapped_column(ForeignKey("purchase_units.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(50))
    email: Mapped[str | None] = mapped_column(String(254))
    title: Mapped[str | None] = mapped_column(String(100))


class CrmLead(EditablePipelineRecord):
    __tablename__ = "crm_leads"
    __table_args__ = (CheckConstraint("status IN ('new','converted')", name="ck_crm_lead_status"),)
    name: Mapped[str] = mapped_column(String(200))
    company: Mapped[str | None] = mapped_column(String(255))
    contact_name: Mapped[str | None] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(50))
    source: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="new")
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_units.id"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("crm_contacts.id"))
    conversion_digest: Mapped[str | None] = mapped_column(String(64))


class CrmOpportunity(EditablePipelineRecord):
    __tablename__ = "crm_opportunities"
    __table_args__ = (
        CheckConstraint(
            "stage IN ('new','qualified','proposal','won','lost')", name="ck_crm_stage"
        ),
        CheckConstraint("amount >= 0", name="ck_crm_amount"),
    )
    customer_id: Mapped[int] = mapped_column(ForeignKey("purchase_units.id"), index=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("crm_leads.id"), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(16), default="new", index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0.00"))
    quote_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), unique=True)


class CrmFollowup(PipelineRecord):
    __tablename__ = "crm_followups"
    __table_args__ = (
        CheckConstraint(
            "lead_id IS NOT NULL OR customer_id IS NOT NULL", name="ck_crm_followup_target"
        ),
        Index("ix_crm_followups_due", "tenant_id", "completed_at", "next_at"),
    )
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_units.id"), index=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("crm_leads.id"), index=True)
    opportunity_id: Mapped[int | None] = mapped_column(
        ForeignKey("crm_opportunities.id"), index=True
    )
    content: Mapped[str] = mapped_column(Text)
    next_action: Mapped[str | None] = mapped_column(String(500))
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CrmQuoteVersion(PipelineRecord):
    __tablename__ = "crm_quote_versions"
    __table_args__ = (UniqueConstraint("opportunity_id", "version", name="uq_crm_quote_version"),)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("crm_opportunities.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    order_id: Mapped[int] = mapped_column(ForeignKey("sales_orders.id"), unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
