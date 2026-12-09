"""Immutable package pins on an enterprise offer and workspace configuration reports."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ReadyItem(_Fields):
    kind: Literal["foundation", "system", "industry", "custom", "employee"]
    status: Literal["ready"]
    name: str = Field(min_length=1, max_length=500)
    package_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PendingCustomItem(_Fields):
    kind: Literal["custom"]
    status: Literal["pending_custom"]
    name: str = Field(min_length=1, max_length=500)


ManifestItem = Annotated[ReadyItem | PendingCustomItem, Field(discriminator="status")]


class SolutionStep(_Fields):
    action: str = Field(min_length=1, max_length=500)
    items: list[ManifestItem] = Field(min_length=1, max_length=32)


class SolutionManifest(_Fields):
    steps: list[SolutionStep] = Field(min_length=1, max_length=32)


class ItemReport(_Fields):
    step_index: int = Field(strict=True, ge=0, lt=32)
    item_index: int = Field(strict=True, ge=0, lt=32)
    status: Literal["verified", "pending", "failed", "pending_custom"]
    detail: str = Field(default="", max_length=300)


class WorkspaceReport(_Fields):
    workspace_life_id: UUID
    approval_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    receipt_id: UUID
    previous_receipt_id: UUID | None = None
    items: list[ItemReport] = Field(min_length=1, max_length=1024)

    def matches(self, manifest: SolutionManifest) -> bool:
        positions = [
            (step_index, item_index, item.status == "pending_custom")
            for step_index, step in enumerate(manifest.steps)
            for item_index, item in enumerate(step.items)
        ]
        return positions == [
            (item.step_index, item.item_index, item.status == "pending_custom")
            for item in self.items
        ]


def workspace_package_rights(db, owner_id: int, manifest: SolutionManifest) -> dict:
    """Evaluate current account rights separately from the immutable approved terms."""
    from sqlalchemy import select

    from modstore_server.catalog_store import load_store
    from modstore_server.market_shared import market_item_public, purchase_is_current
    from modstore_server.models import CatalogItem, Purchase
    from modstore_server.solution_advisor_catalog import _verified_market_manifest
    from modstore_server.solution_manifest import _private_releases

    pins: dict[str, set[tuple[str, str, str]]] = {}
    for step in manifest.steps:
        for item in step.items:
            if isinstance(item, ReadyItem):
                pins.setdefault(item.package_id, set()).add((item.kind, item.version, item.sha256))

    access = dict.fromkeys(pins, False)
    modes: dict[str, str] = {}
    rights = {"package_access": access, "package_install_modes": modes}
    public_ids: set[str] = set()
    custom_ids: set[str] = set()
    for package_id, candidates in pins.items():
        if len(candidates) == 1:
            kind, _, _ = next(iter(candidates))
            (custom_ids if kind == "custom" else public_ids).add(package_id)

    if custom_ids:
        for row in _private_releases(owner_id):
            mid = row["id"]
            if mid in custom_ids and row["owner_user_id"] == owner_id:
                if ("custom", row["version"], row["sha256"]) in pins[mid]:
                    access[mid] = True
                    modes[mid] = "workspace"

    if not public_ids:
        return rights
    rows = db.scalars(select(CatalogItem).where(CatalogItem.pkg_id.in_(public_ids))).all()
    if not rows:
        return rights
    records = {
        (row.get("id"), row.get("version")): row
        for row in load_store(strict=True)["packages"]
        if isinstance(row, dict)
    }
    purchases = set(
        db.scalars(
            select(Purchase.catalog_id).where(
                Purchase.user_id == owner_id, Purchase.catalog_id.in_([row.id for row in rows])
            )
        )
    )
    for row in rows:
        _, version, sha256 = next(iter(pins[row.pkg_id]))
        record = records.get((row.pkg_id, version))
        if (
            row.version != version
            or row.sha256 != sha256
            or not market_item_public(row)
            or row.delist_reason
            or not record
            or record.get("stored_filename") != row.stored_filename
        ):
            continue
        if not _verified_market_manifest(row, record, require_signature=True):
            continue
        modes[row.pkg_id] = "workspace" if row.price == 0 else "market_managed"
        access[row.pkg_id] = (
            row.price == 0
            or row.author_id == owner_id
            or (row.id in purchases and purchase_is_current(db, owner_id, row.id))
        )
    return rights
