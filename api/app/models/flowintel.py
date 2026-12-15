from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)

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

    id = Column(Integer, primary_key=True, index=True)
    sink_id = Column(
        Integer, ForeignKey("sinks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_uuid = Column(String(36), nullable=False, index=True)
    # The case's id in Flowintel.
    case_id = Column(Integer, nullable=False)
    title = Column(String(255), nullable=False)
    sent = Column(JSON, nullable=False, default=dict)

    completed = Column(Boolean, nullable=False, default=False)
    # The case's finish date the outcome was taken at: a case completed again
    # later is read again.
    outcome_finish_date = Column(String(64), nullable=True)
    # Sightings reported, "type|value" -> positive or false-positive.
    outcome = Column(JSON, nullable=True)
    outcome_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=True)
