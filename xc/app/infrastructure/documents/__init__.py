from app.infrastructure.documents.shipment_document_generator_impl import (
    LegacyShipmentDocumentGenerator,
)
from app.infrastructure.documents.shipment_resources import (
    LegacyGeneratorLoadResult,
    load_legacy_shipment_document_generator,
)

__all__ = [
    "LegacyGeneratorLoadResult",
    "load_legacy_shipment_document_generator",
    "LegacyShipmentDocumentGenerator",
]
