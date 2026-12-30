from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class Organisation(Base):
    __tablename__ = "organisations"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str | None]
    description: Mapped[str | None]
    date_created: Mapped[datetime]
    date_modified: Mapped[datetime]
    type: Mapped[str | None] = mapped_column(String(255))
    nationality: Mapped[str | None] = mapped_column(String(255))
    sector: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[int]
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    contacts: Mapped[str | None]
    local: Mapped[bool]
    restricted_to_domain: Mapped[str | None]
    landing_page: Mapped[str | None]
    # Indicator scoring: points added to (or taken off) the score of what
    # this source reports, and an optional ceiling for it.
    score_modifier: Mapped[int] = mapped_column(default=0, server_default="0")
    score_cap: Mapped[int | None]

    users: Mapped[list["User"]] = relationship(
        back_populates="organisation", cascade="all, delete-orphan"
    )
