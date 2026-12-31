from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModuleSettings(Base):
    __tablename__ = "module_settings"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    module_name: Mapped[str | None] = mapped_column(unique=True)
    created: Mapped[datetime]
    modified: Mapped[datetime]
    enabled: Mapped[bool] = mapped_column(default=False)
    config: Mapped[dict] = mapped_column(JSON, default={})


class UserModuleSettings(Base):
    """What a user has a module queried with instead of the shared config."""

    __tablename__ = "user_module_settings"
    __table_args__ = (UniqueConstraint("user_id", "module_name"),)

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    module_name: Mapped[str] = mapped_column(String(255))
    config: Mapped[dict] = mapped_column(JSON)
