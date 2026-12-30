from typing import Any

from sqlalchemy import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Setting(Base):
    __tablename__ = "settings"
    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    namespace: Mapped[str | None] = mapped_column(unique=True, index=True)
    value: Mapped[Any | None] = mapped_column(JSON)
