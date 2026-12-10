"""add TAXII 2.1 collections

Revision ID: c8d9e0f1a2b3
Revises: b7c8d9e0f1a2
Create Date: 2026-12-10 12:00:00.000000

TAXII 2.1 collections (one detection profile's indicators, as STIX) and the
objects they serve, with the taxii:read scope for Org Admin, User,
Publisher and Read Only, and taxii:manage for Org Admin and Publisher.
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "c8d9e0f1a2b3"
down_revision = "b7c8d9e0f1a2"
branch_labels = None
depends_on = None

_SCOPES = {
    "taxii:read": [2, 3, 4, 6],
    "taxii:manage": [2, 4],
}


def upgrade():
    op.create_table(
        "taxii_collections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uuid", sa.String(36), nullable=False),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organisations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "profile_id",
            sa.Integer(),
            sa.ForeignKey("detection_profiles.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("valid_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("refresh_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("member_count", sa.Integer(), nullable=True),
        sa.Column("object_count", sa.Integer(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changes_since", sa.BigInteger(), nullable=True),
        sa.Column("sync_error", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "title"),
    )
    op.create_index("ix_taxii_collections_id", "taxii_collections", ["id"])
    op.create_index(
        "ix_taxii_collections_uuid", "taxii_collections", ["uuid"], unique=True
    )
    op.create_index("ix_taxii_collections_org_id", "taxii_collections", ["org_id"])
    op.create_index(
        "ix_taxii_collections_profile_id", "taxii_collections", ["profile_id"]
    )

    op.create_table(
        "taxii_objects",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "collection_id",
            sa.Integer(),
            sa.ForeignKey("taxii_collections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stix_id", sa.String(255), nullable=False),
        sa.Column("stix_type", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("date_added", sa.DateTime(timezone=True), nullable=False),
        sa.Column("indicator_uuid", sa.String(36), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("object", sa.JSON(), nullable=False),
        sa.UniqueConstraint("collection_id", "stix_id"),
    )
    op.create_index(
        "ix_taxii_objects_collection_added",
        "taxii_objects",
        ["collection_id", "date_added"],
    )
    op.create_index(
        "ix_taxii_objects_collection_indicator",
        "taxii_objects",
        ["collection_id", "indicator_uuid"],
    )

    conn = op.get_bind()
    for scope, role_ids in _SCOPES.items():
        for role_id in role_ids:
            conn.execute(
                sa.text("""
                    UPDATE roles
                    SET scopes = scopes || CAST(:new_scopes AS jsonb)
                    WHERE id = :role_id
                      AND NOT (scopes @> CAST(:new_scopes AS jsonb))
                      AND NOT (scopes @> '["*"]'::jsonb)
                    """),
                {"new_scopes": json.dumps([scope]), "role_id": role_id},
            )


def downgrade():
    conn = op.get_bind()
    for scope, role_ids in _SCOPES.items():
        for role_id in role_ids:
            conn.execute(
                sa.text(
                    "UPDATE roles SET scopes = scopes - :scope WHERE id = :role_id"
                ),
                {"scope": scope, "role_id": role_id},
            )
    op.drop_table("taxii_objects")
    op.drop_table("taxii_collections")
