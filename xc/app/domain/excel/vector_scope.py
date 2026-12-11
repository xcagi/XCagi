"""Persistent Excel index ownership; authority is resolved by the application."""

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ExcelVectorOwner:
    tenant_id: str
    actor_id: str
    mod_id: str

    def __post_init__(self):
        if not self.actor_id or any(
            not isinstance(value, str) or len(value) > 512 for value in self.values
        ):
            raise ValueError("Excel index owner is invalid")

    @property
    def values(self) -> tuple[str, str, str]:
        return self.tenant_id, self.actor_id, self.mod_id


def require_excel_owner(owner: ExcelVectorOwner | None) -> ExcelVectorOwner:
    if not isinstance(owner, ExcelVectorOwner):
        raise PermissionError("Excel index ownership is required")
    return owner


class ScopedExcelVectorStore(Protocol):
    def read_index_receipt(
        self, index_id: str, *, owner: ExcelVectorOwner
    ) -> dict[str, Any] | None: ...

    def replace_index(
        self,
        index_id: str,
        name: str,
        source_file: str,
        chunks: list[dict[str, Any]],
        *,
        owner: ExcelVectorOwner,
    ) -> int: ...

    def query(
        self,
        index_id: str,
        query_vector: list[float],
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
        *,
        owner: ExcelVectorOwner,
    ) -> list[dict[str, Any]]: ...

    def list_indexes(self, *, owner: ExcelVectorOwner) -> list[dict[str, Any]]: ...

    def delete_index(self, index_id: str, *, owner: ExcelVectorOwner) -> bool: ...
