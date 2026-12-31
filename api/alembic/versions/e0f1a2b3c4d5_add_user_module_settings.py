"""add users' own module settings

Revision ID: e0f1a2b3c4d5
Revises: d9e0f1a2b3c4
Create Date: 2026-12-31 10:00:00.000000

The credentials, such as a personal API key, a user has a misp-module queried
with instead of the shared ones in module_settings.
"""

import sqlalchemy as sa

from alembic import op

revision = "e0f1a2b3c4d5"
down_revision = "d9e0f1a2b3c4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_module_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("module_name", sa.String(255), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.UniqueConstraint("user_id", "module_name"),
    )
    op.create_index("ix_user_module_settings_id", "user_module_settings", ["id"])


def downgrade():
    op.drop_table("user_module_settings")
