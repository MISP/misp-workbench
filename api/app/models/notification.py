from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    type: Mapped[str]
    entity_type: Mapped[str | None] = mapped_column(String(255))
    entity_uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=False
    )
    read: Mapped[bool | None] = mapped_column(default=False)
    payload: Mapped[dict] = mapped_column(JSON, default={})
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime | None]
