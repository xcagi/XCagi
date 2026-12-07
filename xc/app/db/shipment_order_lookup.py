"""The shipment order-number index is derived exclusively from the stored document."""

from __future__ import annotations

import hashlib
import json

import sqlalchemy as sa

INDEX_NAME = "ix_shipment_records_tenant_order_lookup"
TRIGGER_NAME = "trg_shipment_records_order_lookup"
FUNCTION_NAME = "invalidate_shipment_order_lookup"
TABLE = sa.table(
    "shipment_records",
    sa.column("id", sa.Integer),
    sa.column("tenant_id", sa.Integer),
    sa.column("parsed_data", sa.Text),
    sa.column("order_number_digest", sa.String(64)),
)


def shipment_order_number(raw) -> str:
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        parsed = {}
    document = parsed.get("document") if isinstance(parsed, dict) else None
    return str(document.get("order_number") or "").strip() if isinstance(document, dict) else ""


def order_number_digest(number: str) -> str:
    return hashlib.sha256(number.encode("utf-8", errors="surrogatepass")).hexdigest()


def digest_for_insert(context) -> str:
    raw = context.get_current_parameters().get("parsed_data")
    return order_number_digest(shipment_order_number(raw))


def install_invalidation(connection) -> None:
    """An older process may still update just parsed_data after this migration."""
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME}")
        connection.exec_driver_sql(
            f"""CREATE TRIGGER {TRIGGER_NAME} AFTER UPDATE OF parsed_data
                ON shipment_records WHEN NEW.parsed_data IS NOT OLD.parsed_data
                AND NEW.order_number_digest IS OLD.order_number_digest
                BEGIN UPDATE shipment_records SET order_number_digest = NULL WHERE id = NEW.id; END"""
        )
    elif connection.dialect.name == "postgresql":
        connection.exec_driver_sql(
            f"""CREATE OR REPLACE FUNCTION {FUNCTION_NAME}() RETURNS trigger
                LANGUAGE plpgsql AS $$
                BEGIN NEW.order_number_digest := NULL; RETURN NEW; END $$"""
        )
        connection.exec_driver_sql(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON shipment_records")
        connection.exec_driver_sql(
            f"""CREATE TRIGGER {TRIGGER_NAME} BEFORE UPDATE OF parsed_data ON shipment_records
                FOR EACH ROW WHEN (NEW.parsed_data IS DISTINCT FROM OLD.parsed_data
                AND NEW.order_number_digest IS NOT DISTINCT FROM OLD.order_number_digest)
                EXECUTE FUNCTION {FUNCTION_NAME}()"""
        )
    else:
        raise ValueError(f"Unsupported shipment database: {connection.dialect.name}")


def backfill_pending_order_numbers(connection) -> None:
    """Fill the migration's existing rows in bounded pages inside its transaction."""
    columns = TABLE.c
    pending = columns.order_number_digest.is_(None)
    query = (
        sa.select(columns.id, columns.parsed_data).where(pending).order_by(columns.id).limit(256)
    )
    # Lock only the bounded legacy subset. Current writers store their digest at insert/update.
    query = query.with_for_update()
    update = (
        TABLE.update()
        .where(
            columns.id == sa.bindparam("row_id"),
            pending,
            columns.parsed_data.is_not_distinct_from(sa.bindparam("original")),
        )
        .values(order_number_digest=sa.bindparam("digest"))
    )
    last_id = None
    while True:
        page = query if last_id is None else query.where(columns.id > last_id)
        rows = connection.execute(page).all()
        if not rows:
            break
        connection.execute(
            update,
            [
                {
                    "row_id": row.id,
                    "original": row.parsed_data,
                    "digest": order_number_digest(shipment_order_number(row.parsed_data)),
                }
                for row in rows
            ],
        )
        last_id = rows[-1].id
        if len(rows) < 256:
            break
    if (
        last_id is not None
        and connection.scalar(sa.select(columns.id).where(pending).limit(1)) is not None
    ):
        raise RuntimeError("Shipment records changed during order-number backfill; retry migration")
