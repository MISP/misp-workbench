from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Servo(Base):
    """A user-authored OpenSearch ingest pipeline (Tech Lab transformation servo).

    Postgres is the source of truth: ``processors`` is compiled into an
    ``_ingest/pipeline`` named ``servo_<slug>`` and referenced from the
    API-owned chain pipeline. See ``app.services.tech_lab.servos.chain``.
    """

    __tablename__ = "servos"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    processors: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    target_index: Mapped[str] = mapped_column(String(255), default="misp-attributes")
    enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    position: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def drops_documents(self) -> bool:
        """Whether this servo can discard attributes at ingestion.

        Derived from the processors rather than stored, so it can never drift
        out of step with them. The import is deferred because the chain service
        imports this module.
        """
        from app.services.tech_lab.servos.chain import drops_documents

        return drops_documents(self.processors)


class ServoRun(Base):
    """One backfill: re-running the ingest chain over existing attributes.

    A backfill is `_update_by_query` against `misp-attributes`. OpenSearch runs
    it asynchronously and hands back a task id, so the row carries that id and
    is filled in as the task is polled. It records what was asked for
    (`filter_query`) as well as what happened, because a backfill rewrites live
    documents and "which ones did we touch, and when" is the question asked
    afterwards.
    """

    __tablename__ = "servo_runs"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # Lucene filter the operator scoped the run to; empty means every attribute.
    filter_query: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    # OpenSearch's own task id, e.g. "bqDK0KuGSnGylyPBiuetgg:14721".
    opensearch_task_id: Mapped[str | None] = mapped_column(String(128))
    celery_task_id: Mapped[str | None] = mapped_column(String(128))
    total: Mapped[int] = mapped_column(default=0)
    updated: Mapped[int] = mapped_column(default=0)
    failure_count: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
