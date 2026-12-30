from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, Enum, ForeignKey
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.event import DistributionLevel

if TYPE_CHECKING:
    from app.models.tag import Tag


class Galaxy(Base):
    __tablename__ = "galaxies"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    name: Mapped[str]
    type: Mapped[str]
    description: Mapped[str]
    version: Mapped[int]
    icon: Mapped[str]
    namespace: Mapped[str]
    enabled: Mapped[bool] = mapped_column(default=False)
    local_only: Mapped[bool] = mapped_column(default=False)
    kill_chain_order: Mapped[dict | None] = mapped_column(JSON, default={})
    default: Mapped[bool] = mapped_column(default=False)
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"), index=True)
    orgc_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"), index=True)
    created: Mapped[datetime]
    modified: Mapped[datetime]
    distribution: Mapped[DistributionLevel] = mapped_column(
        Enum(DistributionLevel, name="distribution_level"),
        default=DistributionLevel.INHERIT_EVENT,
    )
    clusters: Mapped[list["GalaxyCluster"]] = relationship(lazy="subquery")


class GalaxyCluster(Base):
    __tablename__ = "galaxy_clusters"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    uuid: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), unique=True, default=uuid4
    )
    collection_uuid: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    type: Mapped[str]
    value: Mapped[str]
    tag_name: Mapped[str]
    description: Mapped[str]
    galaxy_id: Mapped[int] = mapped_column(ForeignKey("galaxies.id"), index=True)
    source: Mapped[str | None]
    authors: Mapped[Any | None] = mapped_column(JSON, default={})
    version: Mapped[int | None]
    distribution: Mapped[DistributionLevel] = mapped_column(
        Enum(DistributionLevel, name="distribution_level"),
        default=DistributionLevel.INHERIT_EVENT,
    )
    sharing_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("sharing_groups.id"), index=True
    )
    org_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"), index=True)
    orgc_id: Mapped[int] = mapped_column(ForeignKey("organisations.id"), index=True)
    extends_uuid: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    extends_version: Mapped[int | None]
    published: Mapped[bool] = mapped_column(default=False)
    deleted: Mapped[bool] = mapped_column(default=False)
    elements: Mapped[list["GalaxyElement"]] = relationship(lazy="subquery")
    relations: Mapped[list["GalaxyClusterRelation"]] = relationship(
        lazy="subquery", foreign_keys="[GalaxyClusterRelation.galaxy_cluster_id]"
    )


class GalaxyElement(Base):
    __tablename__ = "galaxy_elements"
    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    key: Mapped[str]
    value: Mapped[str]
    galaxy_cluster_id: Mapped[int] = mapped_column(
        ForeignKey("galaxy_clusters.id"), index=True
    )


class GalaxyClusterRelation(Base):
    __tablename__ = "galaxy_cluster_relations"
    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    galaxy_cluster_id: Mapped[int] = mapped_column(
        ForeignKey("galaxy_clusters.id"), index=True
    )
    referenced_galaxy_cluster_id: Mapped[int] = mapped_column(
        ForeignKey("galaxy_clusters.id"), index=True
    )
    referenced_galaxy_cluster_uuid: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    referenced_galaxy_cluster_type: Mapped[str]
    galaxy_cluster_uuid: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    distribution: Mapped[DistributionLevel] = mapped_column(
        Enum(DistributionLevel, name="distribution_level"),
        default=DistributionLevel.INHERIT_EVENT,
    )
    sharing_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("sharing_groups.id"), index=True
    )
    default: Mapped[bool] = mapped_column(default=False)
    tags: Mapped[list["GalaxyClusterRelationTag"]] = relationship(lazy="subquery")


class GalaxyClusterRelationTag(Base):
    __tablename__ = "galaxy_cluster_relation_tags"
    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    galaxy_cluster_relation_id: Mapped[int] = mapped_column(
        ForeignKey("galaxy_cluster_relations.id"), index=True
    )
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("tags.id", ondelete="CASCADE"), index=True
    )
    tag: Mapped["Tag"] = relationship(lazy="subquery")
