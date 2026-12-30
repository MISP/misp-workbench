from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class FlowintelCase(Base):
    """The Flowintel case a Flowintel sink keeps for one event.

    Re-publishing the event adds what is new to this case rather than opening
    another. ``sent`` is what the sink added, ``"type|value"`` -> whether it
    went flagged for IDS: the attributes whose verdicts come back as
    sightings once the case is completed (``outcome``). ``sent`` is
    ``{"attributes": {"type|value": to_ids}, "objects": {object uuid:
    Flowintel object id}}``.
    """

    __tablename__ = "flowintel_cases"
    __table_args__ = (UniqueConstraint("sink_id", "event_uuid"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    sink_id: Mapped[int] = mapped_column(
        ForeignKey("sinks.id", ondelete="CASCADE"), index=True
    )
    event_uuid: Mapped[str] = mapped_column(String(36), index=True)
    # The case's id in Flowintel.
    case_id: Mapped[int]
    title: Mapped[str] = mapped_column(String(255))
    sent: Mapped[dict] = mapped_column(JSON, default=dict)

    completed: Mapped[bool] = mapped_column(default=False)
    # The case's finish date the outcome was taken at: a case completed again
    # later is read again.
    outcome_finish_date: Mapped[str | None] = mapped_column(String(64))
    # Sightings reported, "type|value" -> positive or false-positive.
    outcome: Mapped[dict | None] = mapped_column(JSON)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
