from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Hunt(Base):
    __tablename__ = "hunts"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    query: Mapped[str] = mapped_column(Text)
    hunt_type: Mapped[str] = mapped_column(String(50), default="opensearch")
    index_target: Mapped[str | None] = mapped_column(String(50), default="attributes")
    status: Mapped[str] = mapped_column(String(50), default="active")
    last_run_at: Mapped[datetime | None]
    last_match_count: Mapped[int | None] = mapped_column(default=0)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime | None]


class HuntRunHistory(Base):
    __tablename__ = "hunt_run_history"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    hunt_id: Mapped[int] = mapped_column(
        ForeignKey("hunts.id", ondelete="CASCADE"), index=True
    )
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    match_count: Mapped[int]
