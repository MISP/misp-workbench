from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class LabFolder(Base):
    __tablename__ = "lab_folders"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("lab_folders.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(255))
    visibility: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabNotebook(Base):
    __tablename__ = "lab_notebooks"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    folder_id: Mapped[int | None] = mapped_column(
        ForeignKey("lab_folders.id", ondelete="SET NULL")
    )
    visibility: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, default="", server_default="")
    cell_outputs: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    last_executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabNotebookPin(Base):
    """Per-user notebook pin. Composite PK on ``(user_id, notebook_id)``.

    Pinning is a viewer preference, not a property of the notebook itself —
    two users can pin the same global notebook independently, and unpinning
    only affects the current user's view.
    """

    __tablename__ = "lab_notebook_pins"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    notebook_id: Mapped[int] = mapped_column(
        ForeignKey("lab_notebooks.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LabExecution(Base):
    __tablename__ = "lab_executions"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    notebook_id: Mapped[int] = mapped_column(
        ForeignKey("lab_notebooks.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    cell_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="queued")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    outputs: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    execution_count: Mapped[int | None]
    celery_task_id: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
