from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, default=lambda: datetime.now(timezone.utc)
    )
    # Who performed the action. Null means the system (e.g. a scheduled task).
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # How the actor authenticated: "user", "api_key", "system".
    actor_type: Mapped[str] = mapped_column(String(32))
    # Optional pointer to the authenticating credential (e.g. api_key.id).
    actor_credential_id: Mapped[int | None]

    # Generic resource addressing: resource_type is a free-form tag
    # (e.g. "api_key", "event"); resource_id is the numeric PK when applicable.
    resource_type: Mapped[str] = mapped_column(String(64), index=True)
    resource_id: Mapped[int | None] = mapped_column(index=True)

    # Action verb, namespaced by resource (e.g. "api_key.created",
    # "api_key.authenticated"). Namespacing lets consumers filter by feature.
    action: Mapped[str] = mapped_column(String(128), index=True)

    ip_address: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(String(512))

    # Action-specific payload. Never include raw credentials.
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB)

    actor: Mapped["User | None"] = relationship(foreign_keys=[actor_user_id])
