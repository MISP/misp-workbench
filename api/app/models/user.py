from typing import TYPE_CHECKING

from pymisp import MISPEvent
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.auth.utils import role_has_scope
from app.database import Base

if TYPE_CHECKING:
    from app.models.api_key import ApiKey
    from app.models.organisation import Organisation
    from app.models.role import Role
    from app.models.user_setting import UserSetting


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"), index=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))
    email: Mapped[str | None] = mapped_column(unique=True, index=True)
    hashed_password: Mapped[str | None]
    disabled: Mapped[bool | None] = mapped_column(default=False)

    role: Mapped["Role"] = relationship()
    organisation: Mapped["Organisation"] = relationship(back_populates="users")
    settings: Mapped[list["UserSetting"]] = relationship(
        back_populates="user", passive_deletes=True
    )
    api_keys: Mapped[list["ApiKey"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )

    def can_create_pulled_event(self, event: MISPEvent) -> bool:
        """
        see: app/Model/Event.php::_add()
        """
        has_sync = role_has_scope(self.role.scopes, "servers:pull")
        has_admin = role_has_scope(self.role.scopes, "users:*")

        if (
            event.orgc_id is not None
            and event.orgc_id == self.org_id
            and (has_sync or has_admin)
        ):
            return True

        if event.orgc.uuid == self.organisation.uuid and (has_sync or has_admin):
            return True

        return False

    def can_publish_event(self) -> bool:
        return role_has_scope(self.role.scopes, "events:publish")
