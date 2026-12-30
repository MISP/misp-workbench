from uuid import UUID, uuid4

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Taxonomy(Base):
    __tablename__ = "taxonomies"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    namespace: Mapped[str]
    description: Mapped[str]
    version: Mapped[int]
    enabled: Mapped[bool] = mapped_column(default=False)
    exclusive: Mapped[bool] = mapped_column(default=False)
    required: Mapped[bool] = mapped_column(default=False)
    highlighted: Mapped[bool] = mapped_column(default=False)

    predicates: Mapped[list["TaxonomyPredicate"]] = relationship(lazy="subquery")


class TaxonomyPredicate(Base):
    __tablename__ = "taxonomy_predicates"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    taxonomy_id: Mapped[int | None] = mapped_column(
        ForeignKey("taxonomies.id"), index=True
    )
    value: Mapped[str]
    expanded: Mapped[str]
    colour: Mapped[str]
    description: Mapped[str]
    exclusive: Mapped[bool] = mapped_column(default=False)
    numerical_value: Mapped[int | None] = mapped_column(index=True)

    entries: Mapped[list["TaxonomyEntry"]] = relationship(lazy="subquery")


class TaxonomyEntry(Base):
    __tablename__ = "taxonomy_entries"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    taxonomy_predicate_id: Mapped[int | None] = mapped_column(
        ForeignKey("taxonomy_predicates.id"), index=True
    )
    value: Mapped[str]
    expanded: Mapped[str]
    colour: Mapped[str]
    description: Mapped[str]
    numerical_value: Mapped[int | None] = mapped_column(index=True)
