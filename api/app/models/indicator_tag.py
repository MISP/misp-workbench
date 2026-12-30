from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.user import User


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

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    indicator_uuid: Mapped[str] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(128))
    value: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(String(255), index=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped["User | None"] = relationship(foreign_keys=[user_id])
