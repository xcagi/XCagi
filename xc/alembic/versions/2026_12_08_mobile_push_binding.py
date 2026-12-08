"""Add installation and session evidence to the existing device registration."""

import logging

from alembic import op
import sqlalchemy as sa

revision = "2026_12_08_push_binding"
down_revision = "2026_12_07_shipment_lookup"
branch_labels = None
depends_on = None


def upgrade():
    table = "mobile_device_tokens"
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(table):
        from app.db.models.mobile_device import MobileDeviceToken

        MobileDeviceToken.__table__.create(bind, checkfirst=True)
        return
    columns = {field["name"] for field in sa.inspect(bind).get_columns(table)}
    provider = (
        "coalesce(nullif(trim(push_provider), ''), 'fcm')"
        if "push_provider" in columns
        else "'fcm'"
    )
    endpoint = (
        "coalesce(nullif(push_token, ''), fcm_token)" if "push_token" in columns else "fcm_token"
    )
    ambiguous = bind.execute(
        sa.text(f"""
        SELECT count(*) FROM (
          SELECT lower({provider}),
                 trim({endpoint})
          FROM mobile_device_tokens
          GROUP BY 1, 2 HAVING count(DISTINCT user_id) > 1
        ) AS conflicts
    """)
    ).scalar_one()
    if ambiguous:
        logging.getLogger(__name__).warning(
            "Preserved %d ambiguous historical push destinations for original-owner review",
            ambiguous,
        )
    for name, kind in (
        ("binding_hash", sa.String(64)),
        ("endpoint_hash", sa.String(64)),
        ("binding_sequence", sa.BigInteger()),
        ("session_row_id", sa.Integer()),
        ("session_digest", sa.String(64)),
        ("binding_tenant_id", sa.Integer()),
    ):
        if name not in columns:
            op.add_column(table, sa.Column(name, kind, nullable=True))
    for name in ("binding_hash", "endpoint_hash"):
        op.create_index("uq_mobile_push_" + name, table, [name], unique=True, if_not_exists=True)


def downgrade():
    # Preserve installation history while earlier clients and fallback polling coexist.
    pass
