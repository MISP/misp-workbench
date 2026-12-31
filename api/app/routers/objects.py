from uuid import UUID
from typing import Optional

from app.auth import privileges
from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import events as events_repository
from app.repositories import modules as modules_repository
from app.repositories import objects as objects_repository
from app.schemas import module as module_schemas
from app.schemas import object as object_schemas
from app.schemas import user as user_schemas
from app.worker import tasks
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Security,
    status,
    Response,
)
from sqlalchemy.orm import Session
from fastapi_pagination import Page, Params

router = APIRouter()


async def get_objects_parameters(
    event_uuid: Optional[str] = None,
    deleted: Optional[bool] = False,
    template_uuid: list[UUID] = None,
):
    return {
        "event_uuid": event_uuid,
        "deleted": deleted,
        "template_uuid": template_uuid,
    }


@router.get("/objects/", response_model=Page[object_schemas.Object])
def get_objects(
    params: dict = Depends(get_objects_parameters),
    page_params: Params = Depends(),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:read"]
    ),
) -> Page[object_schemas.Object]:
    return objects_repository.get_objects_from_opensearch(
        page_params,
        params["event_uuid"],
        params["deleted"],
        params["template_uuid"],
    )


@router.get("/objects/search")
async def search_objects(
    query: str = Query(..., min_length=0),
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=100),
    sort_by: Optional[str] = Query("@timestamp", pattern="^(_score|@timestamp)$"),
    sort_order: Optional[str] = Query("desc", pattern="^(asc|desc)$"),
    include_deleted: bool = Query(False),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:read"]
    ),
):
    from_value = (page - 1) * size

    return objects_repository.search_objects(
        query,
        page,
        from_value,
        size,
        sort_by,
        sort_order,
        include_deleted=include_deleted,
    )


@router.get("/objects/{object_uuid}", response_model=object_schemas.Object)
def get_object_by_id(
    object_uuid: UUID,
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:read"]
    ),
):
    os_object = objects_repository.get_object_from_opensearch(object_uuid)
    if os_object is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Object not found"
        )
    return os_object


@router.post(
    "/objects/",
    response_model=object_schemas.Object,
    status_code=status.HTTP_201_CREATED,
)
def create_object(
    object: object_schemas.ObjectCreate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:create"]
    ),
):

    if object.event_uuid:
        event = events_repository.get_event_from_opensearch(object.event_uuid)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Event UUID is required"
        )

    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    object.event_uuid = event.uuid
    created = objects_repository.create_object(db=db, object=object)
    events_repository.mark_event_modified(event.uuid)
    return created


@router.patch("/objects/{object_uuid}", response_model=object_schemas.Object)
def update_object(
    object_uuid: UUID,
    object: object_schemas.ObjectUpdate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:update"]
    ),
):
    updated = objects_repository.update_object(
        db=db, object_uuid=object_uuid, object=object
    )
    events_repository.mark_event_modified(updated.event_uuid)
    return updated


@router.delete("/objects/{object_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_object(
    object_uuid: UUID,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:delete"]
    ),
):
    os_object = objects_repository.get_object_from_opensearch(object_uuid)
    objects_repository.delete_object(db=db, object_uuid=object_uuid)
    events_repository.mark_event_modified(os_object.event_uuid)

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/objects/{object_uuid}/enrich")
def enrich_object(
    object_uuid: UUID,
    enrichment: module_schemas.ObjectEnrichment,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["objects:read", "modules:query"]
    ),
):
    """What a module that takes whole objects finds from this one. Nothing is
    added to the event. Files attached to the object are sent along if the
    caller may download them."""
    os_object = objects_repository.get_object_from_opensearch(object_uuid)
    if os_object is None or os_object.deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Object not found"
        )
    os_object.attributes = [a for a in os_object.attributes if not a.deleted]
    misp_object = os_object.to_misp_format(
        include_attachments=privileges.may(request, user, "attachments:download")
    )
    try:
        return modules_repository.query_module_with_object(
            db, enrichment.module, misp_object, user_id=user.id
        )
    except modules_repository.ModuleNotEnabledError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
