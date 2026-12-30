from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DetectionProfile(Base):
    """What goes to a kind of security control, defined once.

    ``rules`` select consolidated indicators (types, TLP ceiling, tags, score,
    age, sources, trust, to_ids, warninglists, validation issues; see
    ``app.schemas.detection_profile.ProfileRules``). ``granularity`` says
    whether outputs referencing the profile send those indicators or the
    attributes behind them. An ``auto_approve`` profile is a rule of the
    review queue: what it selects is approved without a review.
    """

    __tablename__ = "detection_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    granularity: Mapped[str] = mapped_column(
        String(16), default="indicators", server_default="indicators"
    )
    rules: Mapped[dict] = mapped_column(JSON, default=dict)
    auto_approve: Mapped[bool] = mapped_column(default=False, server_default="false")
    # The approval gate: when a run's changes need approving (see
    # app.repositories.profile_gate). None: never held.
    gate: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
