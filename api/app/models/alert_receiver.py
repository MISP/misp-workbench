from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.organisation import Organisation


class AlertReceiver(Base):
    """An inbound alert webhook: a SIEM or SOAR posts its alerts, in its own
    shape, to /webhooks/alerts/{token}, and ``mapping`` (JMESPath) reads the
    values they hit out of them, reported as sightings by its organisation.
    """

    __tablename__ = "alert_receivers"
    __table_args__ = (UniqueConstraint("org_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organisations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    # The sender it was set up for (splunk, elastic, ...), or generic.
    preset: Mapped[str] = mapped_column(String(32), default="generic")
    # JMESPath expressions: records, values, type, source, timestamp,
    # attribute_uuid (see app.repositories.alert_receivers).
    mapping: Mapped[dict] = mapped_column(JSON)
    # Only values some attribute holds are reported: an alert also carries
    # the internal hosts it was raised for.
    only_known: Mapped[bool] = mapped_column(default=True)
    # Requests a minute; past it the sender gets a 429.
    rate_limit: Mapped[int] = mapped_column(default=120)
    enabled: Mapped[bool] = mapped_column(default=True)
    # Addresses or networks it accepts alerts from; empty: anywhere.
    allowed_ips: Mapped[list] = mapped_column(JSON, default=list)

    # The token is in the URL; only its SHA-256 is kept.
    token_prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    last_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ip: Mapped[str | None] = mapped_column(String(64))
    received_count: Mapped[int] = mapped_column(default=0)
    sightings_count: Mapped[int] = mapped_column(default=0)
    # Why the last request was refused (mapping, size, JSON), if it was.
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The last body received, cut short, to test the mapping against.
    last_payload: Mapped[str | None] = mapped_column(Text)

    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Sightings are reported as this organisation's.
    organisation: Mapped["Organisation"] = relationship(lazy="joined")
