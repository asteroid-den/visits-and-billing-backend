"""billing schema: billing records and the inbox

Revision ID: df53d8640541
Revises: 13293b64f7ea
Create Date: 2026-12-10 19:34:33.038043+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "df53d8640541"
down_revision: str | Sequence[str] | None = "13293b64f7ea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def str_enum(name: str, *values: str) -> sa.Enum:
    # The values as a snapshot: text with a CHECK named ck_<table>_<name>, as the models' StrEnum columns
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=16)


def upgrade() -> None:
    op.execute("CREATE SCHEMA billing")
    op.create_table(
        "billing_records",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("visit_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("status", str_enum("billingstatus", "created", "reversed"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_billing_records_amount_not_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_records")),
        schema="billing",
    )
    # Only one active billing record per visit
    op.create_index(
        "uq_billing_records_active_visit_id",
        "billing_records",
        ["visit_id"],
        unique=True,
        schema="billing",
        postgresql_where=sa.text("status = 'created'"),
    )
    op.create_table(
        "inbox",
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_inbox")),
        schema="billing",
    )


def downgrade() -> None:
    op.execute("DROP SCHEMA billing CASCADE")
