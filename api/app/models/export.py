from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Export(Base):
    """An async IOC export job.

    A user supplies an OpenSearch query against the attributes or events
    index plus a target format; a Celery task runs the query, transforms the
    results, and stores the artifact in local/Garage storage. The row tracks
    job state and a pointer (``storage_key``) to the produced file.
    """

    __tablename__ = "exports"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    query: Mapped[str] = mapped_column(Text)
    index_target: Mapped[str] = mapped_column(String(50), default="attributes")
    format: Mapped[str] = mapped_column(String(20), default="json")
    # Event distribution level for MISP-format exports (0–4); null otherwise.
    distribution: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(50), default="queued")
    storage_key: Mapped[str | None] = mapped_column(String(512))
    file_size: Mapped[int | None]
    record_count: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(128))
    # Recurring exports: when ``schedule`` is set the job is registered with the
    # redbeat scheduler and re-runs in place (overwriting its own artifact).
    schedule: Mapped[dict | None] = mapped_column(JSON)
    scheduled_task_name: Mapped[str | None] = mapped_column(String(128))
    schedule_enabled: Mapped[bool] = mapped_column(default=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # sha256 of the stored artifact, served as its ETag: a re-run that produces
    # the same bytes keeps answering conditional requests with a 304.
    checksum: Mapped[str | None] = mapped_column(String(64))
    # Incremental feeds: every run also writes a delta of what changed since the
    # previous run. ``cursor`` is the unix time the latest run read the index
    # at; the full artifact is current as of it.
    incremental: Mapped[bool] = mapped_column(default=False, server_default="false")
    # A detection profile selecting what the export holds, instead of (and
    # combined with) ``query``.
    profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("detection_profiles.id", ondelete="SET NULL"), index=True
    )
    cursor: Mapped[int | None] = mapped_column(BigInteger)
    # Options of the detection formats (suricata, zeek, rpz).
    format_options: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExportDelta(Base):
    """What changed between two runs of an incremental export.

    Covers attributes written at or after ``since`` and up to ``until`` (the
    run's cursor), soft-deleted ones included as tombstones. Consecutive deltas
    chain: each one's ``since`` is the previous one's ``until``.
    """

    __tablename__ = "export_deltas"
    __table_args__ = (UniqueConstraint("export_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    export_id: Mapped[int] = mapped_column(
        ForeignKey("exports.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int]
    since: Mapped[int] = mapped_column(BigInteger)
    until: Mapped[int] = mapped_column(BigInteger)
    storage_key: Mapped[str] = mapped_column(String(512))
    record_count: Mapped[int] = mapped_column(default=0)
    file_size: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExportToken(Base):
    """A read-only credential for one export, carried in its URL so security
    tools that can't send an Authorization header can fetch it. Only its
    sha256 is kept. The same shape as an EDL's token (``EdlToken``)."""

    __tablename__ = "export_tokens"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    export_id: Mapped[int] = mapped_column(
        ForeignKey("exports.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    # The token's first characters, to tell tokens apart.
    prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Addresses or networks it may be used from; empty: anywhere.
    allowed_ips: Mapped[list] = mapped_column(JSON, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_ip: Mapped[str | None] = mapped_column(String(64))
    use_count: Mapped[int] = mapped_column(default=0)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
