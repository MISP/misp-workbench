from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TaxiiCollection(Base):
    """A TAXII 2.1 collection: one detection profile's indicators, as STIX.

    Kept in step with the profile every ``refresh_minutes`` (see
    ``app.repositories.taxii``): what joins is added, what changes gets a new
    version, what leaves a new version that has expired. Clients poll the
    objects stored here (``TaxiiObject``), never the search index.
    """

    __tablename__ = "taxii_collections"
    __table_args__ = (UniqueConstraint("org_id", "title"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    # The collection's TAXII id.
    uuid: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    # Deleting a profile a collection reads is refused (see
    # detection_profiles.users_of).
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("detection_profiles.id", ondelete="RESTRICT"), index=True
    )
    # An indicator is valid this many days after it was last seen.
    valid_days: Mapped[int] = mapped_column(default=30)
    refresh_minutes: Mapped[int] = mapped_column(default=15)
    enabled: Mapped[bool] = mapped_column(default=True)

    # Indicators in the profile at the last sync.
    member_count: Mapped[int | None]
    # Objects a client can fetch, expired ones included.
    object_count: Mapped[int | None]
    # The last sync, successful or not.
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Indicators written since then (epoch seconds) are looked at again by
    # the next sync. None: every member is (first sync, settings changed).
    changes_since: Mapped[int | None] = mapped_column(BigInteger)
    sync_error: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaxiiObject(Base):
    """The current version of one STIX object of a collection.

    ``date_added`` is when this version was added: distinct across a
    collection, so it pages without ties. ``indicator_uuid`` is the
    consolidated indicator it was made from (none for identities);
    ``active`` is false once that indicator left the profile, and the
    version stored is then the expired one.
    """

    __tablename__ = "taxii_objects"
    __table_args__ = (
        UniqueConstraint("collection_id", "stix_id"),
        Index("ix_taxii_objects_collection_added", "collection_id", "date_added"),
        Index(
            "ix_taxii_objects_collection_indicator", "collection_id", "indicator_uuid"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    collection_id: Mapped[int] = mapped_column(
        ForeignKey("taxii_collections.id", ondelete="CASCADE")
    )
    stix_id: Mapped[str] = mapped_column(String(255))
    stix_type: Mapped[str] = mapped_column(String(64))
    # The object's ``modified``, its version.
    version: Mapped[str] = mapped_column(String(32))
    date_added: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    indicator_uuid: Mapped[str | None] = mapped_column(String(36))
    active: Mapped[bool] = mapped_column(default=True)
    object: Mapped[dict] = mapped_column(JSON)
