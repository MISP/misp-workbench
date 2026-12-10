"""Tags on indicators themselves (see ``app.repositories.indicator_tags``)."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Security, status
from sqlalchemy.orm import Session

from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import indicator_tags as tags_repository
from app.schemas import indicator as indicator_schemas
from app.schemas import user as user_schemas

router = APIRouter()

TAG = ["indicators:tag"]


def _change(db: Session, request: Request, user, ids: list[str], add, remove) -> dict:
    try:
        return tags_repository.change(
            db, ids, add=add, remove=remove, user_id=user.id, request=request
        )
    except tags_repository.InvalidTag as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))
    except tags_repository.UnknownIndicators as error:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"No indicators {', '.join(error.ids[:10])}"
        )


@router.post("/indicators/tags", response_model=indicator_schemas.IndicatorTagsChanged)
def change_tags(
    change: indicator_schemas.IndicatorTagsChange,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=TAG),
):
    """Add and remove local tags on up to 500 indicators at a time. Local
    tags are on the value: they survive rebuilds, reach any source that
    reports it later, and are never written to attributes or events. TLP and
    validation tags can't be local."""
    return _change(
        db,
        request,
        user,
        _uuids(change.indicators),
        change.add,
        change.remove,
    )


@router.post(
    "/indicators/{indicator_uuid}/tags",
    response_model=indicator_schemas.IndicatorTagsChanged,
)
def add_tags(
    indicator_uuid: UUID,
    tags: indicator_schemas.IndicatorTags,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=TAG),
):
    """Tag an indicator itself (see ``POST /indicators/tags``)."""
    return _change(db, request, user, [str(indicator_uuid)], tags.tags, [])


@router.delete(
    "/indicators/{indicator_uuid}/tags",
    response_model=indicator_schemas.IndicatorTagsChanged,
)
def remove_tags(
    indicator_uuid: UUID,
    request: Request,
    tag: list[str] = Query(..., max_length=20, description="A local tag to remove"),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=TAG),
):
    """Take local tags off an indicator. Its derived tags stay: an attribute
    or event carrying the same tag still gives it to the indicator."""
    return _change(db, request, user, [str(indicator_uuid)], [], tag)


def _uuids(values: list[str]) -> list[str]:
    try:
        return [str(UUID(v)) for v in values]
    except ValueError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"Not an indicator uuid: {error}"
        )
