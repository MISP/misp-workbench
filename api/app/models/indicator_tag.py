from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.database import Base


class IndicatorTag(Base):
    """A tag an analyst put on an indicator: on the value, not on any of the
    attributes that report it.

    Keyed by the indicator's uuid, which derives from its type and value, as
    review decisions are: the tag holds for the value whichever sources
    report it, survives rebuilds, and reaches a source that reports the
    value later. Indicators carry these as ``local_tags`` and, with the tags
    derived from their attributes and events, in ``tags``. Every change is
    also in the audit log (``indicator_tag.*``).
    """

    __tablename__ = "indicator_tags"
    __table_args__ = (
        UniqueConstraint("indicator_uuid", "name", name="uq_indicator_tags_name"),
    )

    id = Column(Integer, primary_key=True, index=True)
    indicator_uuid = Column(String(36), nullable=False, index=True)
    type = Column(String(128), nullable=False)
    value = Column(Text, nullable=False)
    name = Column(String(255), nullable=False, index=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at = Column(DateTime(timezone=True), nullable=False)

    user = relationship("User", foreign_keys=[user_id])
