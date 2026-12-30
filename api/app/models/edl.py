from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Edl(Base):
    """An external dynamic list: one detection profile's values of one kind
    (IPs, domains, URLs or hashes), in the format a firewall vendor expects.

    It is rebuilt every ``refresh_minutes`` into storage and served from
    there, at a URL carrying one of its tokens (``EdlToken``).
    """

    __tablename__ = "edls"
    __table_args__ = (UniqueConstraint("org_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    # Deleting a profile an EDL reads is refused (see detection_profiles.users_of).
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("detection_profiles.id", ondelete="RESTRICT"), index=True
    )
    list_type: Mapped[str] = mapped_column(String(20))
    vendor: Mapped[str] = mapped_column(String(20))
    # At most this many entries, the highest scored; null: the vendor's.
    max_entries: Mapped[int | None]
    include_subdomains: Mapped[bool] = mapped_column(default=False)
    refresh_minutes: Mapped[int] = mapped_column(default=15)
    enabled: Mapped[bool] = mapped_column(default=True)

    storage_key: Mapped[str | None] = mapped_column(String(512))
    # sha256 of the list, its ETag.
    checksum: Mapped[str | None] = mapped_column(String(64))
    entry_count: Mapped[int | None]
    # Entries left out by max_entries, the lowest scored.
    truncated: Mapped[int | None]
    built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    build_error: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EdlToken(Base):
    """A read-only credential for one EDL, carried in its URL (firewalls
    can't send an Authorization header). Only its sha256 is kept."""

    __tablename__ = "edl_tokens"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    edl_id: Mapped[int] = mapped_column(
        ForeignKey("edls.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    # The token's first characters, to tell tokens apart.
    prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Addresses or networks it may be used from; empty: anywhere.
    allowed_ips: Mapped[list] = mapped_column(JSON, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_ip: Mapped[str | None] = mapped_column(String(64))
    use_count: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
