"""add indicator tags

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1
Create Date: 2026-12-10 12:00:00.000000

Tags on indicators themselves, the value whichever sources report it, kept
apart from the tags derived from attributes and events so they survive
rebuilds; and the indicators:tag scope (Org Admin and Publisher, who also
review indicators).

"""

import json

import sqlalchemy as sa
from alembic import op

revision = "b7c8d9e0f1a2"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None

# Built-in roles (see 1a2b3c4d5e6f): Org Admin and Publisher.
_CURATOR_ROLES = [2, 4]
_SCOPES = ["indicators:tag"]


def upgrade():
    op.create_table(
        "indicator_tags",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("indicator_uuid", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=128), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("indicator_uuid", "name", name="uq_indicator_tags_name"),
    )
    op.create_index("ix_indicator_tags_id", "indicator_tags", ["id"])
    op.create_index(
        "ix_indicator_tags_indicator_uuid", "indicator_tags", ["indicator_uuid"]
    )
    op.create_index("ix_indicator_tags_name", "indicator_tags", ["name"])
    op.create_index("ix_indicator_tags_user_id", "indicator_tags", ["user_id"])

    conn = op.get_bind()
    for role_id in _CURATOR_ROLES:
        conn.execute(
            sa.text("""
                UPDATE roles
                SET scopes = scopes || CAST(:new_scopes AS jsonb)
                WHERE id = :role_id
                  AND NOT (scopes @> CAST(:new_scopes AS jsonb))
                  AND NOT (scopes @> '["*"]'::jsonb)
                """),
            {"new_scopes": json.dumps(_SCOPES), "role_id": role_id},
        )


def downgrade():
    conn = op.get_bind()
    for role_id in _CURATOR_ROLES:
        for scope in _SCOPES:
            conn.execute(
                sa.text(
                    "UPDATE roles SET scopes = scopes - :scope WHERE id = :role_id"
                ),
                {"scope": scope, "role_id": role_id},
            )
    op.drop_index("ix_indicator_tags_user_id", table_name="indicator_tags")
    op.drop_index("ix_indicator_tags_name", table_name="indicator_tags")
    op.drop_index("ix_indicator_tags_indicator_uuid", table_name="indicator_tags")
    op.drop_index("ix_indicator_tags_id", table_name="indicator_tags")
    op.drop_table("indicator_tags")
