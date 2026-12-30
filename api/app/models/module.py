from datetime import datetime

from sqlalchemy import JSON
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
