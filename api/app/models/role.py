from datetime import datetime

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str | None] = mapped_column(unique=True)
    created: Mapped[datetime | None]
    modified: Mapped[datetime | None]
    scopes: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    default_role: Mapped[bool] = mapped_column(default=False)
