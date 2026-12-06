"""Compatibility imports for installations using the historical resource path."""

import os

from app.infrastructure.documents.shipment_workbook import (
    PurchaseUnitInfo as PurchaseUnitInfo,
)
from app.infrastructure.documents.shipment_workbook import (
    ShipmentDocument as ShipmentDocument,
)
from app.infrastructure.documents.shipment_workbook import (
    ShipmentDocumentGenerator as _ShipmentDocumentGenerator,
)
from app.infrastructure.documents.shipment_workbook import (
    _load_workbook_with_repair as _load_workbook_with_repair,
)


class ShipmentDocumentGenerator(_ShipmentDocumentGenerator):
    """Use the template and database directory alongside this installed entry point."""

    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
    OUTPUT_FOLDER = os.path.join(SCRIPT_DIR, "outputs")
