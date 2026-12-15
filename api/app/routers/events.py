import json

from typing import Annotated, Optional
from uuid import UUID
from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import events as events_repository
from app.repositories import tags as tags_repository
from app.repositories import attachments as attachments_repository
from app.repositories import objects as objects_repository
from app.repositories import stream_exports as stream_exports_repository
from app.schemas import event as event_schemas
from app.schemas import user as user_schemas
from app.schemas import object as object_schemas
from app.schemas import vulnerability as vulnerability_schemas
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    Security,
    UploadFile,
    Form,
    Query,
)
from fastapi_pagination import Page, Params
from sqlalchemy.orm import Session
from starlette import status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from app.services.runtime_settings import RuntimeSettings
from app.services.runtime_settings_provider import get_runtime_settings

router = APIRouter()


async def get_events_parameters(
    info: Optional[str] = Query(None),
    deleted: Optional[bool] = Query(None),
    uuid: Optional[str] = Query(None),
    include_attributes: bool = Query(False),
):
    return {
        "info": info,
        "deleted": deleted,
        "uuid": uuid,
        "include_attributes": include_attributes,
    }


@router.get("/events/", response_model=Page[event_schemas.Event])
async def get_events(
    params: dict = Depends(get_events_parameters),
    page_params: Params = Depends(),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
) -> Page[event_schemas.Event]:
    return events_repository.get_events_from_opensearch(
        page_params,
        params["info"],
        params["deleted"],
        params["uuid"],
    )


@router.get("/events/search")
async def search_events(
    query: str = Query(..., min_length=0),
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=100),
    sort_by: Optional[str] = Query("@timestamp", pattern="^(_score|@timestamp)$"),
    sort_order: Optional[str] = Query("desc", pattern="^(asc|desc)$"),
    include_deleted: bool = Query(False),
    match_attributes: bool = Query(
        True,
        description=(
            "Also match events that hold an attribute matching the query, so "
            "searching a value finds the events it is in. False searches the "
            "events' own fields only."
        ),
    ),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
):

    from_value = (page - 1) * size

    return events_repository.search_events(
        query, page, from_value, size, sort_by, sort_order,
        include_deleted=include_deleted,
        match_attributes=match_attributes,
    )


@router.get("/events/histogram")
async def get_events_histogram(
    query: str = Query(..., min_length=0),
    interval: Optional[str] = Query("1d", pattern="^(1d|1w|1M)$"),
    include_deleted: bool = Query(False),
    match_attributes: bool = Query(True),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
):
    return events_repository.search_events_histogram(
        query,
        interval,
        include_deleted=include_deleted,
        match_attributes=match_attributes,
    )


@router.get("/events/export")
async def export_events(
    request: Request,
    query: str = Query("", min_length=0),
    format: Optional[str] = Query("json"),
    include_deleted: bool = Query(False),
    runtime_settings: RuntimeSettings = Depends(get_runtime_settings),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
):
    try:
        export = await run_in_threadpool(
            stream_exports_repository.prepare_event_export,
            query,
            format,
            include_deleted,
        )
    except stream_exports_repository.RestSearchError as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(error))

    max_concurrent = await run_in_threadpool(
        runtime_settings.get_value, "exports.max_concurrent_per_user", 3
    )
    return await stream_exports_repository.to_response(
        export, request, user_id=user.id, max_concurrent=max_concurrent
    )


@router.post("/events/force-index", status_code=status.HTTP_202_ACCEPTED)
def force_index(
    uuid: Optional[UUID] = Query(None),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
):
    from app.worker import tasks as _tasks

    if uuid is not None:
        os_event = events_repository.get_event_from_opensearch(uuid)
        if os_event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
            )
        _tasks.handle_updated_event(str(os_event.uuid))
        return JSONResponse(
            content={"message": f"Event {uuid} has been re-indexed."},
            status_code=status.HTTP_202_ACCEPTED,
        )

    uuids = events_repository.get_event_uuids_from_opensearch()
    for event_uuid in uuids:
        _tasks.handle_updated_event(str(event_uuid))
    return JSONResponse(
        content={"message": "Indexing job dispatched for all events."},
        status_code=status.HTTP_202_ACCEPTED,
    )


@router.get("/events/retention/preview")
def retention_preview(
    period_days: int = Query(..., ge=1),
    runtime_settings: RuntimeSettings = Depends(get_runtime_settings),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["settings:read"]
    ),
):
    retention = runtime_settings.get("retention") or {}
    exempt_tags = retention.get("exempt_tags", ["retention:exempt"])
    return events_repository.count_events_for_retention(period_days, exempt_tags)


@router.get("/events/retention/status")
def retention_status(
    runtime_settings: RuntimeSettings = Depends(get_runtime_settings),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:read"]
    ),
):
    retention = runtime_settings.get("retention") or {}
    return {
        "enabled": retention.get("enabled", False),
        "period_days": retention.get("period_days", 365),
        "warning_days": retention.get("warning_days", 30),
        "exempt_tags": retention.get("exempt_tags", ["retention:exempt"]),
    }


@router.get("/events/{event_uuid}", response_model=event_schemas.Event)
def get_event_by_uuid(
    event_uuid: UUID,
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
) -> event_schemas.Event:
    os_event = events_repository.get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )
    return os_event


@router.get("/events/{event_uuid}/misp-json")
def get_event_misp_json(
    event_uuid: UUID,
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
) -> dict:
    """Return the event in MISP's own event API shape (``{"Event": {...}}``).

    The event graph is rendered client-side by pivotick-graph-transformer,
    which reads MISP-standard JSON. Rather than teach it a second schema, the
    event is serialized with the same ``to_misp_format()`` used to push events
    to remote MISP servers - one canonical format, already tested.

    Unlike ``GET /events/{event_uuid}``, this pulls the event *full*: the graph
    needs every attribute and object, not just the event header. Attachment
    payloads are left out - the graph only draws the metadata, and inlining
    base64 blobs would dwarf the rest of the response.
    """
    event = events_repository.get_event_from_opensearch(event_uuid, full=True)

    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    return event.to_misp_format(include_attachments=False)


@router.post(
    "/events/", response_model=event_schemas.Event, status_code=status.HTTP_201_CREATED
)
def create_event(
    event_create_request: event_schemas.EventCreate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:create"]
    ),
) -> event_schemas.Event:
    existing = events_repository.get_event_by_info(event_create_request.info)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An event with this info already exists",
        )
    event_create_request.user_id = user.id
    event_create_request.org_id = user.org_id

    return events_repository.create_event(db=db, event=event_create_request)


@router.patch("/events/{event_uuid}", response_model=event_schemas.Event)
def update_event(
    event_uuid: UUID,
    event: event_schemas.EventUpdate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
) -> event_schemas.Event:
    return events_repository.update_event(db=db, event_uuid=event_uuid, event=event)


@router.delete("/events/{event_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(
    event_uuid: UUID,
    force: Optional[bool] = Query(False),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:delete"]
    ),
):
    return events_repository.delete_event(db=db, event_uuid=event_uuid, force=force)


@router.post(
    "/events/{event_uuid}/tag/{tag}",
    status_code=status.HTTP_201_CREATED,
)
def tag_event(
    event_uuid: UUID,
    tag: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
):
    event = events_repository.get_event_from_opensearch(event_uuid)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    tag = tags_repository.get_or_create_tag_by_name(db, tag_name=tag)

    tags_repository.tag_event(db=db, event=event, tag=tag)
    events_repository.mark_event_modified(event.uuid)

    return Response(status_code=status.HTTP_201_CREATED)


@router.delete(
    "/events/{event_uuid}/tag/{tag}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def untag_event(
    event_uuid: UUID,
    tag: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
):
    event = events_repository.get_event_from_opensearch(event_uuid)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    tag = tags_repository.get_tag_by_name(db, tag_name=tag)
    if tag is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found"
        )

    tags_repository.untag_event(db=db, event=event, tag=tag)
    events_repository.mark_event_modified(event.uuid)

    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/events/{event_uuid}/upload_attachments/",
    status_code=status.HTTP_200_OK,
    response_model=list[object_schemas.Object],
)
async def upload_attachments(
    event_uuid: UUID,
    attachments: list[UploadFile],
    attachments_meta: Annotated[str, Form()],
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
):
    db_event = events_repository.get_event_from_opensearch(event_uuid)

    if db_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    if attachments_meta:
        attachments_meta = json.loads(attachments_meta)

    objects = attachments_repository.upload_attachments_to_event(
        db=db,
        event=db_event,
        attachments=attachments,
        attachments_meta=attachments_meta,
    )
    events_repository.mark_event_modified(db_event.uuid)

    return objects


@router.get(
    "/events/{event_uuid}/attachments", response_model=Page[object_schemas.Object]
)
def get_event_attachments(
    event_uuid: str,
    page_params: Params = Depends(),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
):
    db_event = events_repository.get_event_from_opensearch(UUID(event_uuid))
    if db_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    return objects_repository.get_objects_from_opensearch(
        page_params,
        event_uuid=str(db_event.uuid),
        deleted=False,
        template_uuid=[
            "688c46fb-5edb-40a3-8273-1af7923e2215"  # TODO: get the object template from the json file
        ],
    )



@router.post("/events/{event_uuid}/publish")
def publish(
    event_uuid: UUID,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:publish"]
    ),
):
    os_event = events_repository.get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    events_repository.publish_event(os_event)

    return JSONResponse(
        content={"message": f"Event {event_uuid} has been published."},
        status_code=status.HTTP_200_OK,
    )


@router.post("/events/{event_uuid}/unpublish")
def unpublish(
    event_uuid: UUID,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:publish"]
    ),
):
    os_event = events_repository.get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    events_repository.unpublish_event(os_event)

    return JSONResponse(
        content={"message": f"Event {event_uuid} has been unpublished."},
        status_code=status.HTTP_200_OK,
    )


@router.post("/events/{event_uuid}/toggle-correlation")
def toggle_correlation(
    event_uuid: UUID,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:update"]
    ),
):
    os_event = events_repository.get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    events_repository.toggle_event_correlation(os_event)

    return JSONResponse(
        content={
            "message": f"Event {event_uuid} disable_correlation has been toggled."
        },
        status_code=status.HTTP_200_OK,
    )


@router.post("/events/{event_uuid}/import")
def import_data(
    event_uuid: UUID,
    db: Session = Depends(get_db),
    data: dict = {},
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["events:import"]
    ),
):
    os_event = events_repository.get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    try:
        result = events_repository.import_data(db, event=os_event, data=data)
        events_repository.mark_event_modified(os_event.uuid)
        return JSONResponse(
            content=result,
            status_code=status.HTTP_202_ACCEPTED,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An error occurred during import: {str(e)}",
        )


@router.get(
    "/events/{event_uuid}/vulnerabilities",
    response_model=list[vulnerability_schemas.Vulnerability],
)
def get_event_vulnerabilities(
    event_uuid: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["events:read"]),
) -> list[vulnerability_schemas.Vulnerability]:
    os_event = events_repository.get_event_from_opensearch(UUID(event_uuid))
    if os_event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Event not found"
        )

    return events_repository.get_event_vulnerabilities(
        db,
        event_uuid=str(os_event.uuid),
    )
