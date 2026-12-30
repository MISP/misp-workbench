from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class IndicatorReview(Base):
    """An analyst's decision on an indicator: approved, rejected or snoozed.

    Keyed by the indicator's uuid, which derives from its type and value: a
    decision holds for the value whichever sources report it, and outlives
    the indicator (a rejected value that comes back is still rejected).
    ``pending`` is a decision taken back. Every decision is also in the
    audit log (``indicator_review.*``).
    """

    __tablename__ = "indicator_reviews"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    indicator_uuid: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    type: Mapped[str] = mapped_column(String(128))
    value: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Rejected with the value added to the "Rejected in review" warninglist.
    warninglisted: Mapped[bool] = mapped_column(default=False, server_default="false")
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    user: Mapped["User | None"] = relationship(foreign_keys=[user_id])
