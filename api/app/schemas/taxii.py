from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class CollectionBase(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    # The detection profile whose indicators it serves.
    profile_id: int
    # An indicator is valid this many days after it was last seen.
    valid_days: int = Field(30, ge=1, le=3650)
    refresh_minutes: int = Field(15, ge=1, le=7 * 24 * 60)
    enabled: bool = True


class CollectionCreate(CollectionBase):
    pass


class CollectionUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    profile_id: Optional[int] = None
    valid_days: Optional[int] = Field(None, ge=1, le=3650)
    refresh_minutes: Optional[int] = Field(None, ge=1, le=7 * 24 * 60)
    enabled: Optional[bool] = None


class Collection(CollectionBase):
    id: int
    # Its TAXII id.
    uuid: str
    org_id: int
    member_count: Optional[int] = None
    object_count: Optional[int] = None
    synced_at: Optional[datetime] = None
    sync_error: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class Endpoints(BaseModel):
    """Where TAXII clients find the server and its collections."""

    discovery: str
    api_root: str
