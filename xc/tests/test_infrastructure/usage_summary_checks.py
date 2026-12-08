"""Independent SQL oracle for usage receipt fixtures with integer amounts."""

import sqlite3
from contextlib import closing


def sql_summary(db):
    row = db.execute(
        """
        WITH receipts AS (
            SELECT COALESCE(NULLIF(json_extract(payload,'$.entry_type'),''),'model_call') AS kind,
                   COALESCE(json_extract(payload,'$.cost_units'),0) AS cost,
                   COALESCE(json_extract(payload,'$.total_tokens'),0) AS tokens,
                   json_extract(payload,'$.refund.status') = 'refunded' AS refunded,
                   COALESCE(json_extract(payload,'$.refund.cost_units'),0) AS refund
            FROM entries WHERE state='complete'
        )
        SELECT COUNT(*) AS entry_count, COALESCE(SUM(cost),0) AS cost_units_total,
               COALESCE(SUM(tokens),0) AS token_total, COUNT(*) FILTER(WHERE kind='model_call') AS model_entry_count,
               COALESCE(SUM(cost) FILTER(WHERE kind='model_call'),0) AS model_cost_units_total,
               COUNT(*) FILTER(WHERE kind='tool_call') AS tool_entry_count,
               COALESCE(SUM(cost) FILTER(WHERE kind='tool_call'),0) AS tool_cost_units_total,
               COUNT(*) FILTER(WHERE refunded) AS refund_entry_count,
               COALESCE(SUM(refund) FILTER(WHERE refunded),0) AS refund_cost_units_total
        FROM receipts
        """
    )
    return {field[0]: int(value) for field, value in zip(row.description, row.fetchone())}


def committed_summary(database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("BEGIN")
        expected = sql_summary(db)
        assert dict(db.execute("SELECT * FROM summary")) == expected
        return expected
