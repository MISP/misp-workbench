from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Server(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str | None] = mapped_column(unique=True)
    # When it was added; unknown for servers added before this was recorded.
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    url: Mapped[str]
    authkey: Mapped[str] = mapped_column()  # TODO: encrypted
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    push: Mapped[bool] = mapped_column(default=False)
    pull: Mapped[bool] = mapped_column(default=False)
    push_sightings: Mapped[bool] = mapped_column(default=False)
    push_galaxy_clusters: Mapped[bool] = mapped_column(default=False)
    pull_galaxy_clusters: Mapped[bool] = mapped_column(default=False)
    last_pulled_id: Mapped[int | None]
    last_pushed_id: Mapped[int | None]
    organisation: Mapped[str | None]
    remote_org_id: Mapped[int]
    publish_without_email: Mapped[bool] = mapped_column(default=False)
    unpublish_event: Mapped[bool] = mapped_column(default=False)
    self_signed: Mapped[bool] = mapped_column(default=False)
    pull_rules: Mapped[dict] = mapped_column(JSON, default={})
    push_rules: Mapped[dict] = mapped_column(JSON, default={})
    cert_file: Mapped[str | None]
    client_cert_file: Mapped[str | None]
    internal: Mapped[bool] = mapped_column(default=False)
    skip_proxy: Mapped[bool] = mapped_column(default=False)
    caching_enabled: Mapped[bool] = mapped_column(default=False)
    priority: Mapped[int] = mapped_column(default=0)
    # Indicator scoring: points added to (or taken off) the score of what
    # this source reports, and an optional ceiling for it.
    score_modifier: Mapped[int] = mapped_column(default=0, server_default="0")
    score_cap: Mapped[int | None]
