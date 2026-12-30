from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.organisation import Organisation
    from app.models.server import Server


class SharingGroup(Base):
    __tablename__ = "sharing_groups"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str | None]
    releasability: Mapped[str | None]
    description: Mapped[str | None]
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    organisation_uuid: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    sync_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    active: Mapped[bool] = mapped_column(default=True)
    created: Mapped[datetime]
    modified: Mapped[datetime]
    local: Mapped[bool] = mapped_column(default=False)
    roaming: Mapped[bool] = mapped_column(default=False)

    sharing_group_organisations: Mapped[list["SharingGroupOrganisation"]] = (
        relationship(lazy="joined")
    )
    sharing_group_servers: Mapped[list["SharingGroupServer"]] = relationship(
        lazy="joined"
    )


class SharingGroupOrganisation(Base):
    __tablename__ = "sharing_group_orgs"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    sharing_group_id: Mapped[int] = mapped_column(ForeignKey("sharing_groups.id"))
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"))
    extend: Mapped[bool] = mapped_column(default=False)

    organisation: Mapped["Organisation"] = relationship()


class SharingGroupServer(Base):
    __tablename__ = "sharing_group_servers"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    sharing_group_id: Mapped[int] = mapped_column(ForeignKey("sharing_groups.id"))
    server_id: Mapped[int] = mapped_column(ForeignKey("servers.id"))
    all_orgs: Mapped[bool] = mapped_column(default=False)

    server: Mapped["Server"] = relationship()
