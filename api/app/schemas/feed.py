from typing import Optional
from uuid import UUID

from app.models.event import DistributionLevel
from app.schemas.secret_mask import SECRET_MASK
from pydantic import BaseModel, ConfigDict, Field, model_validator


class FeedBase(BaseModel):
    name: str
    provider: str
    url: str
    rules: Optional[dict] = None
    enabled: Optional[bool] = False
    distribution: Optional[DistributionLevel] = None
    sharing_group_id: Optional[int] = None
    tag_id: Optional[int] = None
    default: Optional[bool] = False
    source_format: str
    fixed_event: Optional[bool] = False
    delta_merge: Optional[bool] = False
    event_uuid: Optional[UUID] = None
    publish: Optional[bool] = False
    override_ids: Optional[bool] = False
    settings: Optional[dict] = None
    input_source: str
    delete_local_file: Optional[bool] = False
    lookup_visible: Optional[bool] = False
    headers: Optional[dict] = None
    caching_enabled: Optional[bool] = False
    force_to_ids: Optional[bool] = False
    orgc_id: Optional[int] = None
    tag_collection_id: Optional[int] = None
    cached_elements: Optional[int] = None
    coverage_by_other_feeds: Optional[float] = None
    # Indicator scoring: points added to (or taken off) the score of what
    # this source reports, and an optional ceiling for it.
    score_modifier: int = Field(0, ge=-100, le=100)
    score_cap: Optional[int] = Field(None, ge=0, le=100)


class Feed(FeedBase):
    id: int
    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _mask_secrets(self):
        # The names stay readable: they say how the feed authenticates.
        if self.headers:
            self.headers = {name: SECRET_MASK for name in self.headers}
        return self


class FeedCreate(FeedBase):
    pass


class FeedConnectionTest(FeedCreate):
    # The saved feed being edited, if any: its stored headers stand in for the
    # masked ones, as long as its source is unchanged.
    feed_id: Optional[int] = None


class FeedUpdate(FeedBase):
    name: Optional[str] = None
    provider: Optional[str] = None
    url: Optional[str] = None
    rules: Optional[dict] = None
    enabled: Optional[bool] = None
    distribution: Optional[DistributionLevel] = None
    sharing_group_id: Optional[int] = None
    tag_id: Optional[int] = None
    default: Optional[bool] = None
    source_format: Optional[str] = None
    fixed_event: Optional[bool] = None
    delta_merge: Optional[bool] = None
    event_uuid: Optional[UUID] = None
    publish: Optional[bool] = None
    override_ids: Optional[bool] = None
    settings: Optional[dict] = None
    input_source: Optional[str] = None
    delete_local_file: Optional[bool] = None
    lookup_visible: Optional[bool] = None
    headers: Optional[dict] = None
    caching_enabled: Optional[bool] = None
    force_to_ids: Optional[bool] = None
    orgc_id: Optional[int] = None
    tag_collection_id: Optional[int] = None
    cached_elements: Optional[int] = None
    coverage_by_other_feeds: Optional[float] = None
    score_modifier: Optional[int] = Field(None, ge=-100, le=100)
    score_cap: Optional[int] = Field(None, ge=0, le=100)


class FeedEvent(BaseModel):
    """A local event ingested from a feed."""

    uuid: UUID
    info: Optional[str] = None
    date: Optional[str] = None
    timestamp: Optional[int] = None
    # When it was first ingested; unknown for events ingested before it was
    # recorded.
    created_at: Optional[int] = None
    attribute_count: Optional[int] = None
    published: Optional[bool] = None


class FeedEvents(BaseModel):
    total: int
    events: list[FeedEvent]
