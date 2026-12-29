import json
from pathlib import Path
import logging

from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import feeds as feeds_repository
from app.repositories import freetext as freetext_repository
from app.repositories import tasks as tasks_repository
from app.schemas import feed as feed_schemas
from app.schemas import ingest_run as ingest_run_schemas
from app.schemas import outbound as outbound_schemas
from app.schemas import user as user_schemas
from app.services import ingest_runs, outbound
from app.worker import tasks
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Security, UploadFile, status
from sqlalchemy.orm import Session

_DEFAULTS_PATH = Path(__file__).parent.parent / "defaults" / "default-feeds.json"

router = APIRouter()


def _to_dict(value) -> dict:
    """Parse a value that may be a dict, a JSON string, or a doubly-encoded JSON string."""
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
            if isinstance(parsed, str):
                inner = json.loads(parsed)
                if isinstance(inner, dict):
                    return inner
        except (json.JSONDecodeError, ValueError):
            logging.debug("Failed to parse value as JSON or nested JSON in _to_dict; returning empty dict", exc_info=True)
    return {}


@router.get("/feeds/", response_model=list[feed_schemas.Feed])
def get_feeds(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: feed_schemas.Feed = Security(get_current_active_user, scopes=["feeds:read"]),
):
    return feeds_repository.get_feeds(db, skip=skip, limit=limit)


@router.get("/feeds/defaults")
def get_default_feeds(
    user: user_schemas.User = Security(get_current_active_user, scopes=["feeds:read"]),
):
    raw = json.loads(_DEFAULTS_PATH.read_text())
    result = []
    for entry in raw:
        feed = entry["Feed"]
        result.append(
            {
                "name": feed["name"],
                "provider": feed["provider"],
                "url": feed["url"],
                "source_format": feed["source_format"],
                "enabled": feed.get("enabled", False),
                "distribution": int(feed.get("distribution", 0)),
                "fixed_event": feed.get("fixed_event", False),
                "delta_merge": feed.get("delta_merge", False),
                "publish": feed.get("publish", False),
                "override_ids": feed.get("override_ids", False),
                "input_source": feed.get("input_source", "network"),
                "delete_local_file": feed.get("delete_local_file", False),
                "lookup_visible": feed.get("lookup_visible", False),
                "rules": _to_dict(feed.get("rules")),
                "settings": _to_dict(feed.get("settings")),
            }
        )
    return result


@router.get("/feeds/sources", response_model=outbound_schemas.AllowedHosts)
def feed_sources(
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:read"]
    ),
):
    """The hosts feeds may fetch from (runtime setting feeds.source_hosts);
    empty, any host. Lets the feed form flag a URL before it is saved."""
    return {"hosts": outbound.allowed_hosts(outbound.FEEDS)}


@router.get("/feeds/{feed_id}", response_model=feed_schemas.Feed)
def get_feed_by_id(
    feed_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["feeds:read"]),
):
    db_feed = feeds_repository.get_feed_by_id(db, feed_id=feed_id)
    if db_feed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )
    return db_feed


@router.post("/feeds/upload")
def upload_feed_file(
    file: UploadFile = File(...),
    source_format: str = Form(...),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:create"]
    ),
):
    return feeds_repository.store_feed_upload(file=file, source_format=source_format)


def _check_feed_url(url, input_source) -> None:
    """A network feed's URL must be one feeds may fetch from (a local feed's
    is a storage key). Its addresses are checked when it is fetched."""
    if input_source != "network":
        return
    try:
        outbound.check_url(url, outbound.FEEDS)
    except outbound.DestinationRefused as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))


@router.post(
    "/feeds/",
    response_model=feed_schemas.Feed,
    status_code=status.HTTP_201_CREATED,
)
def create_feed(
    feed: feed_schemas.FeedCreate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:create"]
    ),
):
    _check_feed_url(feed.url, feed.input_source)
    return feeds_repository.create_feed(db=db, feed=feed)


@router.get("/feeds/{feed_id}/events", response_model=feed_schemas.FeedEvents)
def get_feed_events(
    feed_id: int,
    limit: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:read"]
    ),
):
    """The local events ingested from the feed, newest first."""
    if feeds_repository.get_feed_by_id(db, feed_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found")
    return feeds_repository.get_feed_events(feed_id, limit=limit)


@router.get("/feeds/{feed_id}/explore")
def explore_misp_feed(
    feed_id: int,
    page: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:read"]
    ),
):
    return feeds_repository.explore_misp_feed(db, feed_id, page=page, limit=limit)


@router.get("/feeds/{feed_id}/explore/{event_uuid}")
def explore_misp_feed_event(
    feed_id: int,
    event_uuid: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:read"]
    ),
):
    return feeds_repository.explore_misp_feed_event(db, feed_id, event_uuid)


@router.post("/feeds/{feed_id}/explore/{event_uuid}/fetch")
def fetch_single_feed_event(
    feed_id: int,
    event_uuid: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:fetch"]
    ),
):
    return feeds_repository.fetch_single_feed_event(db, feed_id, event_uuid, user)


@router.post("/feeds/misp/test-connection")
def test_feed_connection(
    feed: feed_schemas.FeedConnectionTest,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:test-connection"]
    ),
):
    return feeds_repository.test_misp_feed_connection(db=db, feed=feed)


@router.post("/feeds/csv/preview")
def preview_csv_feed(
    settings: dict = None,
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:preview"]
    ),
):
    return feeds_repository.preview_csv_feed(settings=settings)

@router.post("/feeds/json/preview")
def preview_json_feed(
    settings: dict = None,
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:preview"]
    ),
):
    return feeds_repository.preview_json_feed(settings=settings)


@router.post("/feeds/freetext/preview")
def preview_freetext_feed(
    settings: dict = None,
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:preview"]
    ),
):
    return freetext_repository.preview_freetext_feed(settings=settings)


@router.patch("/feeds/{feed_id}", response_model=feed_schemas.Feed)
def update_feed(
    feed_id: int,
    feed: feed_schemas.FeedUpdate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:update"]
    ),
) -> feed_schemas.Feed:
    current = feeds_repository.get_feed_by_id(db, feed_id)
    if current is not None and (feed.url is not None or feed.input_source):
        _check_feed_url(
            feed.url if feed.url is not None else current.url,
            feed.input_source or current.input_source,
        )
    db_feed = feeds_repository.update_feed(db=db, feed_id=feed_id, feed=feed)
    if db_feed is not None and not db_feed.enabled:
        ingest_runs.cancel("feed", feed_id, "the feed was disabled")
    return db_feed


@router.delete("/feeds/{feed_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_feed(
    feed_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["feeds:delete"]
    ),
):
    tasks_repository.delete_scheduled_tasks_for_feed(feed_id)
    ingest_runs.cancel("feed", feed_id, "the feed was deleted")
    return feeds_repository.delete_feed(db=db, feed_id=feed_id)


@router.post("/feeds/{feed_id}/fetch")
def fetch_feed(
    feed_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["feeds:fetch"]),
):
    db_feed = feeds_repository.get_feed_by_id(db, feed_id=feed_id)
    if db_feed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    result = tasks.fetch_feed.delay(feed_id, user.id)
    return {"task": {"id": result.id, "name": "fetch_feed", "status": result.status}}


@router.get("/feeds/{feed_id}/run", response_model=ingest_run_schemas.IngestRunStatus)
def get_feed_run(
    feed_id: int,
    user: user_schemas.User = Security(get_current_active_user, scopes=["feeds:read"]),
):
    """The feed's fetch in progress (queued or running) and its last finished one."""
    return ingest_runs.status("feed", feed_id)


@router.delete(
    "/feeds/{feed_id}/run", response_model=ingest_run_schemas.IngestRunStatus
)
def cancel_feed_run(
    feed_id: int,
    user: user_schemas.User = Security(get_current_active_user, scopes=["feeds:fetch"]),
):
    """Cancel the feed's fetch: the events it has yet to ingest are dropped."""
    ingest_runs.cancel("feed", feed_id, "cancelled by user id=%s" % user.id)
    return ingest_runs.status("feed", feed_id)
