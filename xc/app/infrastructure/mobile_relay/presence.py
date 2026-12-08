"""Add the authenticated owner scope to existing presence records without assigning old rows."""

from typing import Literal

from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


def ensure_presence_scope(
    db: Session, table: Literal["desktop_devices", "mobile_relay_desktops", "mobile_relay_tasks"]
) -> None:
    connection = db.connection()
    if "presence_scope" in {c["name"] for c in inspect(connection).get_columns(table)}:
        return
    statements = {
        "desktop_devices": "ALTER TABLE desktop_devices ADD COLUMN presence_scope TEXT NOT NULL DEFAULT ''",
        "mobile_relay_desktops": "ALTER TABLE mobile_relay_desktops ADD COLUMN presence_scope TEXT NOT NULL DEFAULT ''",
        "mobile_relay_tasks": "ALTER TABLE mobile_relay_tasks ADD COLUMN presence_scope TEXT NOT NULL DEFAULT ''",
    }
    try:
        with db.begin_nested():
            db.execute(text(statements[table]))
    except DBAPIError:
        if "presence_scope" not in {c["name"] for c in inspect(connection).get_columns(table)}:
            raise
