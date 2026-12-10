from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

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

    id = Column(Integer, primary_key=True, index=True)
    # The collection's TAXII id.
    uuid = Column(String(36), nullable=False, unique=True, index=True)
    org_id = Column(
        Integer,
        ForeignKey("organisations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    # Deleting a profile a collection reads is refused (see
    # detection_profiles.users_of).
    profile_id = Column(
        Integer,
        ForeignKey("detection_profiles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    # An indicator is valid this many days after it was last seen.
    valid_days = Column(Integer, nullable=False, default=30)
    refresh_minutes = Column(Integer, nullable=False, default=15)
    enabled = Column(Boolean, nullable=False, default=True)

    # Indicators in the profile at the last sync.
    member_count = Column(Integer, nullable=True)
    # Objects a client can fetch, expired ones included.
    object_count = Column(Integer, nullable=True)
    # The last sync, successful or not.
    synced_at = Column(DateTime(timezone=True), nullable=True)
    # Indicators written since then (epoch seconds) are looked at again by
    # the next sync. None: every member is (first sync, settings changed).
    changes_since = Column(BigInteger, nullable=True)
    sync_error = Column(Text, nullable=True)

    created_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=True)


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

    id = Column(BigInteger, primary_key=True)
    collection_id = Column(
        Integer,
        ForeignKey("taxii_collections.id", ondelete="CASCADE"),
        nullable=False,
    )
    stix_id = Column(String(255), nullable=False)
    stix_type = Column(String(64), nullable=False)
    # The object's ``modified``, its version.
    version = Column(String(32), nullable=False)
    date_added = Column(DateTime(timezone=True), nullable=False)
    indicator_uuid = Column(String(36), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    object = Column(JSON, nullable=False)
