from datetime import datetime, timedelta

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

# An organisation's list syncs from its source URL every sync_every_minutes:
# 0 for manual syncs only, or between these. The sweep runs every 5 minutes,
# which bounds its precision.
SYNC_EVERY_DEFAULT = 24 * 60
SYNC_EVERY_MIN = 15
SYNC_EVERY_MAX = 30 * 24 * 60
# A failing source is retried later and later (the interval doubling with each
# failure in a row), but never later than this, or than the interval itself.
SYNC_BACKOFF_CAP_MINUTES = 24 * 60


class Warninglist(Base):
    """A MISP warninglist: values known to be benign or too common to act on.

    Metadata only. Entries live in the ``misp-warninglist-entries``
    OpenSearch index (the big lists hold a million values each), except for
    ``substring`` and ``regex`` lists, which are few and small and are kept in
    ``patterns`` to be matched in memory.

    An organisation's own list (``org_id``, type ``local``) holds entries of
    several kinds (``WarninglistEntry``). Which indicators it matches is kept
    privately, apart from the MISP lists' hits: only the detection profiles
    that attach it leave those out. See app.repositories.local_warninglists.
    """

    __tablename__ = "warninglists"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    # Unique among the MISP lists, and within an organisation (see the
    # a0b1c2d3e4f5 migration's partial indexes).
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    type: Mapped[str] = mapped_column(String(32))
    category: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int]
    # Attribute types the list applies to; empty means every type.
    matching_attributes: Mapped[list] = mapped_column(JSON, default=list)
    patterns: Mapped[list | None] = mapped_column(JSON)
    entry_count: Mapped[int] = mapped_column(default=0)
    enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    # A plain list (one entry per line) the entries are synced from.
    source_url: Mapped[str | None] = mapped_column(Text)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_error: Mapped[str | None] = mapped_column(Text)
    # How often it is synced, in minutes; 0: only when asked ("Sync now").
    sync_every_minutes: Mapped[int] = mapped_column(
        default=SYNC_EVERY_DEFAULT, server_default=str(SYNC_EVERY_DEFAULT)
    )
    # Syncs in a row that failed, to back off from a failing source.
    sync_failures: Mapped[int] = mapped_column(default=0, server_default="0")

    @property
    def sync_delay_minutes(self):
        """Minutes from the last sync to the next: the list's interval,
        doubled for each failure in a row (up to a day, or the interval if
        longer)."""
        every = self.sync_every_minutes
        if not every or not self.sync_failures:
            return every
        backed_off = every * 2 ** min(self.sync_failures, 16)
        return max(every, min(backed_off, SYNC_BACKOFF_CAP_MINUTES))

    @property
    def next_sync_at(self):
        """When the sweep syncs it next: None for a list synced by hand only
        (or not at all), or one never synced yet (the next sweep does)."""
        if not (self.source_url and self.enabled and self.sync_every_minutes):
            return None
        if self.synced_at is None:
            return None
        return self.synced_at + timedelta(minutes=self.sync_delay_minutes)


class WarninglistEntry(Base):
    """One entry of an organisation's list.

    ``kind``: ``value`` (exact), ``cidr`` (an address range), ``suffix`` (a
    domain and its subdomains) or ``regex``. Expired entries no longer match.
    """

    __tablename__ = "warninglist_entries"
    __table_args__ = (UniqueConstraint("warninglist_id", "kind", "value"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    warninglist_id: Mapped[int] = mapped_column(
        ForeignKey("warninglists.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    value: Mapped[str] = mapped_column(Text)
    comment: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    # manual, import or sync (from source_url)
    origin: Mapped[str] = mapped_column(String(16), default="manual")
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
