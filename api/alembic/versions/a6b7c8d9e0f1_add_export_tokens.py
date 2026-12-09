"""add export tokens

Revision ID: a6b7c8d9e0f1
Revises: f5a6b7c8d9e0
Create Date: 2026-12-09 15:00:00.000000

URL tokens for exports, so security tools can fetch an export with a plain
GET at /export/{token}, as firewalls fetch an EDL. Managing them takes the
existing exports:create scope, so no role changes.

"""

import sqlalchemy as sa
from alembic import op

revision = "a6b7c8d9e0f1"
down_revision = "f5a6b7c8d9e0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "export_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "export_id",
            sa.Integer(),
            sa.ForeignKey("exports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("allowed_ips", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_ip", sa.String(64), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_export_tokens_id", "export_tokens", ["id"])
    op.create_index("ix_export_tokens_export_id", "export_tokens", ["export_id"])
    op.create_index(
        "ix_export_tokens_token_hash", "export_tokens", ["token_hash"], unique=True
    )


def downgrade():
    op.drop_index("ix_export_tokens_token_hash", table_name="export_tokens")
    op.drop_index("ix_export_tokens_export_id", table_name="export_tokens")
    op.drop_index("ix_export_tokens_id", table_name="export_tokens")
    op.drop_table("export_tokens")
