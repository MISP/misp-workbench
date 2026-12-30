from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str]
    colour: Mapped[str]
    exportable: Mapped[bool] = mapped_column(default=False)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organisations.id"))
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    hide_tag: Mapped[bool] = mapped_column(default=False)
    numerical_value: Mapped[int | None]
    is_galaxy: Mapped[bool] = mapped_column(default=False)
    is_custom_galaxy: Mapped[bool] = mapped_column(default=False)
    local_only: Mapped[bool] = mapped_column(default=False)

    def to_misp_format(self):
        """Convert the Tag to a MISP-compatible dictionary representation."""
        return {
            "id": self.id,
            "name": self.name,
            "colour": self.colour,
            "exportable": self.exportable,
            "org_id": self.org_id,
            "user_id": self.user_id,
            "hide_tag": self.hide_tag,
            "numerical_value": self.numerical_value,
            "is_galaxy": self.is_galaxy,
            "is_custom_galaxy": self.is_custom_galaxy,
            "local_only": self.local_only,
        }
