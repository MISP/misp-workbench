from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import JSON, DateTime, Enum, ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.event import DistributionLevel


class Feed(Base):
    __tablename__ = "feeds"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str | None] = mapped_column(unique=True)
    # When it was added; unknown for feeds added before this was recorded.
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    provider: Mapped[str]
    url: Mapped[str]
    rules: Mapped[dict] = mapped_column(JSON, default={})
    enabled: Mapped[bool] = mapped_column(default=False)
    distribution: Mapped[DistributionLevel] = mapped_column(
        Enum(DistributionLevel, name="distribution_level"),
        default=DistributionLevel.ORGANISATION_ONLY,
    )
    sharing_group_id: Mapped[int] = mapped_column(ForeignKey("sharing_groups.id"))
    tag_id: Mapped[int | None] = mapped_column(
        ForeignKey("tags.id", ondelete="SET NULL")
    )
    default: Mapped[bool] = mapped_column(default=False)
    source_format: Mapped[str]
    fixed_event: Mapped[bool] = mapped_column(default=False)
    delta_merge: Mapped[bool] = mapped_column(default=False)
    event_uuid: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    publish: Mapped[bool] = mapped_column(default=False)
    override_ids: Mapped[bool] = mapped_column(default=False)
    settings: Mapped[dict] = mapped_column(JSON, default={})
    input_source: Mapped[str]
    delete_local_file: Mapped[bool] = mapped_column(default=False)
    lookup_visible: Mapped[bool] = mapped_column(default=False)
    headers: Mapped[dict] = mapped_column(JSON, default={})
    caching_enabled: Mapped[bool] = mapped_column(default=False)
    force_to_ids: Mapped[bool] = mapped_column(default=False)
    orgc_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    tag_collection_id: Mapped[int | None]
    cached_elements: Mapped[int] = mapped_column(default=0)
    coverage_by_other_feeds: Mapped[float] = mapped_column(default=0)
    # Indicator scoring: points added to (or taken off) the score of what
    # this source reports, and an optional ceiling for it.
    score_modifier: Mapped[int] = mapped_column(default=0, server_default="0")
    score_cap: Mapped[int | None]
