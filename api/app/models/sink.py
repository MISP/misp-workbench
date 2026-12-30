from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Sink(Base):
    """An outbound destination indicators are pushed to when an event is published.

    ``type`` selects the protocol (Splunk HEC, GELF, syslog/CEF, webhook) and
    the shape of ``config``; ``filters`` selects which attributes of a
    published event are sent. Delivery runs on the dedicated ``sinks`` Celery
    queue, and its outcome is kept on the row so it can be shown in the UI.
    """

    __tablename__ = "sinks"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    type: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Delivery status.
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Attributes delivered over the sink's lifetime.
    delivered_count: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )
    # Deliveries that failed for good, after their retries ran out.
    failed_count: Mapped[int] = mapped_column(default=0, server_default="0")
