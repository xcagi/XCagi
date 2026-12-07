from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import DateTime, Float, Index, Integer, Numeric, String, Text, event, inspect
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.db.db_base import Base
from app.db.mixins import IntegerPrimaryKeyMixin, TenantScopedMixin, TimestampMixin
from app.db.shipment_order_lookup import (
    INDEX_NAME,
    TABLE,
    digest_for_insert,
    install_invalidation,
    order_number_digest,
    shipment_order_number,
)

if TYPE_CHECKING:
    from app.infrastructure.database.fk_validation import ForeignKeyValidator


class ShipmentRecord(IntegerPrimaryKeyMixin, TimestampMixin, TenantScopedMixin, Base):
    __tablename__ = "shipment_records"
    __table_args__ = (Index(INDEX_NAME, "tenant_id", "order_number_digest", "id"),)

    creation_event_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    purchase_unit: Mapped[str] = mapped_column(String, nullable=False)
    unit_id: Mapped[Optional[int]] = mapped_column(Integer)
    product_name: Mapped[str] = mapped_column(String, nullable=False)
    model_number: Mapped[Optional[str]] = mapped_column(String)
    quantity_kg: Mapped[float] = mapped_column(Float, nullable=False)
    quantity_tins: Mapped[int] = mapped_column(Integer, nullable=False)
    tin_spec: Mapped[Optional[float]] = mapped_column(Float)
    unit_price: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2), default=0)
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(10, 2), default=0)
    status: Mapped[str] = mapped_column(String, default="pending")
    printed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    printer_name: Mapped[Optional[str]] = mapped_column(String)
    raw_text: Mapped[Optional[str]] = mapped_column(Text)
    parsed_data: Mapped[Optional[str]] = mapped_column(Text)

    order_number_digest: Mapped[Optional[str]] = mapped_column(
        String(64), nullable=True, default=digest_for_insert
    )

    @validates("parsed_data")
    def _project_order_number(self, key, raw):
        self.order_number_digest = order_number_digest(shipment_order_number(raw))
        return raw

    @validates("unit_id")
    def validate_unit_id(self, key: str, unit_id: Any) -> Any:
        if unit_id is None:
            return unit_id

        if not isinstance(unit_id, int):
            raise ValueError(f"Invalid unit_id type: {type(unit_id)}. Must be integer.")

        if unit_id <= 0:
            raise ValueError(f"Invalid unit_id: {unit_id}. Must be positive integer.")

        return unit_id

    def validate_foreign_keys(self, validator: ForeignKeyValidator) -> bool:
        return validator.validate_purchase_unit_exists(self.unit_id)

    def to_dict_with_validation(self, validator: ForeignKeyValidator) -> dict:
        data = self.to_dict()
        data["_fk_valid"] = self.validate_foreign_keys(validator)
        if self.unit_id and not data["_fk_valid"]:
            data["_fk_warning"] = f"unit_id={self.unit_id} does not exist in purchase_units"
        return data

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "purchase_unit": self.purchase_unit,
            "unit_id": self.unit_id,
            "product_name": self.product_name,
            "model_number": self.model_number,
            "quantity_kg": self.quantity_kg,
            "quantity_tins": self.quantity_tins,
            "tin_spec": self.tin_spec,
            "unit_price": self.unit_price,
            "amount": self.amount,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "printed_at": self.printed_at.isoformat() if self.printed_at else None,
            "printer_name": self.printer_name,
            "raw_text": self.raw_text,
            "parsed_data": self.parsed_data,
        }


@event.listens_for(ShipmentRecord, "after_update")
def _retain_projected_number(mapper, connection, record):
    changes = inspect(record).attrs
    if (
        changes.parsed_data.history.has_changes()
        and not changes.order_number_digest.history.has_changes()
    ):
        # A new payload can legitimately retain its number. An older writer performing the
        # same SQL leaves the digest NULL via the trigger; this mapper knows its exact value.
        connection.execute(
            TABLE.update()
            .where(TABLE.c.id == record.id, TABLE.c.order_number_digest.is_(None))
            .values(
                order_number_digest=order_number_digest(shipment_order_number(record.parsed_data))
            )
        )


@event.listens_for(ShipmentRecord.__table__, "after_create")
def _install_order_lookup_trigger(target, connection, **kwargs):
    install_invalidation(connection)


class ShipmentCreationReceipt(Base):
    """The producer's admitted create command survives deletion of the business row."""

    __tablename__ = "shipment_creation_receipts"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    inputs: Mapped[str] = mapped_column(Text, nullable=False)
    shipment_id: Mapped[Optional[int]] = mapped_column(Integer)
    result: Mapped[Optional[str]] = mapped_column(Text)
