"""add Flowintel cases

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-10 15:00:00.000000

The Flowintel case a Flowintel sink keeps for each event it sent, and what
came back from it once completed.
"""

import sqlalchemy as sa

from alembic import op

revision = "d9e0f1a2b3c4"
down_revision = "c8d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "flowintel_cases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "sink_id",
            sa.Integer(),
            sa.ForeignKey("sinks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_uuid", sa.String(36), nullable=False),
        sa.Column("case_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("sent", sa.JSON(), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("outcome_finish_date", sa.String(64), nullable=True),
        sa.Column("outcome", sa.JSON(), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("sink_id", "event_uuid"),
    )
    op.create_index("ix_flowintel_cases_id", "flowintel_cases", ["id"])
    op.create_index("ix_flowintel_cases_sink_id", "flowintel_cases", ["sink_id"])
    op.create_index("ix_flowintel_cases_event_uuid", "flowintel_cases", ["event_uuid"])


def downgrade():
    op.drop_table("flowintel_cases")
