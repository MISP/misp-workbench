import io
import os
import logging
import tarfile
import uuid as uuid_lib
import zipfile

import requests
from app.models import feed as feed_models
from app.models import event as event_models
from app.repositories import sync as sync_repository
from app.repositories import events as events_repository
from app.repositories import organisations as organisations_repository
from app.schemas import feed as feed_schemas
from app.schemas import user as user_schemas
from app.schemas import attribute as attribute_schemas
from app.schemas import event as event_schemas
from app.schemas.secret_mask import SECRET_MASK
from app.services import ingest_runs, outbound
from app.services.attachments import get_attachment
from app.services.opensearch import get_opensearch_client
from app.worker import tasks
from fastapi import HTTPException, UploadFile, status
from pymisp import MISPEvent
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
import csv
import json

logger = logging.getLogger(__name__)

USER_AGENT = "misp-workbench/" + os.environ.get("APP_VERSION", "")

LOCAL_FILE_PREFIX = "feed-uploads/"
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

# (connect, read) seconds: a feed that stops answering fails instead of holding
# a worker. The read timeout is per read, not for the whole download.
FEED_REQUEST_TIMEOUT = (10, 120)
# A download is capped like an upload.
MAX_DOWNLOAD_BYTES = MAX_UPLOAD_BYTES


def _download(url: str, headers: dict) -> requests.Response:
    """A feed URL, fetched within the outbound rules (allowed hosts, no
    loopback or cloud metadata addresses, redirects checked hop by hop)."""
    try:
        return outbound.get(
            url,
            outbound.FEEDS,
            headers=headers,
            timeout=FEED_REQUEST_TIMEOUT,
            max_bytes=MAX_DOWNLOAD_BYTES,
        )
    except requests.exceptions.InvalidHeader:
        # The original message quotes the value, which may be a credential.
        raise ValueError(
            "a header of the feed is invalid: check it for spaces or line breaks"
        ) from None


def _error_body(response, headers: dict | None) -> str:
    """The body of a failed response, without the header values it may echo."""
    text = response.text
    for name, value in (headers or {}).items():
        if name == "User-Agent" or not isinstance(value, str) or not value.strip():
            continue
        # The whole value, then the credential alone ("Bearer <token>").
        for secret in (value, value.split()[-1]):
            text = text.replace(secret, SECRET_MASK)
    return text


def get_feeds(db: Session, skip: int = 0, limit: int = 100):
    return db.query(feed_models.Feed).offset(skip).limit(limit).all()


def get_feed_by_id(db: Session, feed_id: int) -> feed_models.Feed:
    return db.query(feed_models.Feed).filter(feed_models.Feed.id == feed_id).first()


def _resolve_headers(
    db_feed: feed_models.Feed | None, headers: dict | None, url: str, input_source: str
) -> dict | None:
    """``headers`` with the masked values replaced by the feed's stored ones.

    Only while the feed's source stays the same: otherwise anyone allowed to
    edit a feed could point it at their own host and receive the headers. A
    local feed sends none, so switching to one is fine.
    """
    masked = [name for name, value in (headers or {}).items() if value == SECRET_MASK]
    if not masked:
        return headers
    stored = (db_feed.headers if db_feed is not None else None) or {}
    unknown = [name for name in masked if name not in stored]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"header {', '.join(unknown)} is masked: enter its value",
        )
    if input_source != "local" and (url, input_source) != (
        db_feed.url,
        db_feed.input_source,
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"the feed's source changed: re-enter header {', '.join(masked)} "
            "to keep using it",
        )
    # Behind a shared address (a CDN), Host decides who gets the request.
    if any(
        name.lower() == "host" and name not in masked and value != stored.get(name)
        for name, value in headers.items()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"the Host header changed: re-enter header {', '.join(masked)} "
            "to keep using it",
        )
    return {**headers, **{name: stored[name] for name in masked}}


def create_feed(db: Session, feed: feed_schemas.FeedCreate):
    _resolve_headers(None, feed.headers, feed.url, feed.input_source)
    db_feed = feed_models.Feed(
        name=feed.name,
        provider=feed.provider,
        url=feed.url,
        rules=feed.rules,
        enabled=feed.enabled,
        distribution=feed.distribution,
        sharing_group_id=feed.sharing_group_id,
        tag_id=feed.tag_id,
        default=feed.default,
        source_format=feed.source_format,
        fixed_event=feed.fixed_event,
        delta_merge=feed.delta_merge,
        event_uuid=feed.event_uuid,
        publish=feed.publish,
        override_ids=feed.override_ids,
        settings=feed.settings,
        input_source=feed.input_source,
        delete_local_file=feed.delete_local_file,
        lookup_visible=feed.lookup_visible,
        headers=feed.headers,
        caching_enabled=feed.caching_enabled,
        force_to_ids=feed.force_to_ids,
        orgc_id=feed.orgc_id,
        tag_collection_id=feed.tag_collection_id,
        cached_elements=feed.cached_elements,
        coverage_by_other_feeds=feed.coverage_by_other_feeds,
        score_modifier=feed.score_modifier,
        score_cap=feed.score_cap,
    )

    db.add(db_feed)
    db.commit()
    db.refresh(db_feed)

    return db_feed


def update_feed(
    db: Session,
    feed_id: int,
    feed: feed_schemas.FeedUpdate,
) -> feed_models.Feed:
    # Locked and re-read: a concurrent update must not change the source
    # between checking that the stored headers may be kept and saving them.
    db_feed = (
        db.query(feed_models.Feed)
        .filter(feed_models.Feed.id == feed_id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if db_feed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    feed_patch = feed.model_dump(exclude_unset=True)
    # Headers left out are kept, on the same terms as masked ones.
    headers = _resolve_headers(
        db_feed,
        feed_patch.get("headers", dict.fromkeys(db_feed.headers or {}, SECRET_MASK)),
        feed_patch.get("url", db_feed.url),
        feed_patch.get("input_source", db_feed.input_source),
    )
    if "headers" in feed_patch:
        feed_patch["headers"] = headers
    trust_before = (db_feed.score_modifier, db_feed.score_cap)
    for key, value in feed_patch.items():
        setattr(db_feed, key, value)

    db.add(db_feed)
    db.commit()
    # A source's trust is part of the score of everything it reports.
    if (db_feed.score_modifier, db_feed.score_cap) != trust_before:
        from app.repositories import indicators as indicators_repository

        indicators_repository.request_rebuild()
    db.refresh(db_feed)

    return db_feed


def delete_feed(db: Session, feed_id: int) -> None:
    db_feed = get_feed_by_id(db, feed_id=feed_id)

    if db_feed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    db.delete(db_feed)
    db.commit()


def build_feed_headers(feed) -> dict:
    headers = {"User-Agent": USER_AGENT}
    if feed.headers:
        headers.update(feed.headers)
    return headers


def store_feed_upload(file: UploadFile, source_format: str) -> dict:
    """Persist an uploaded feed file to storage.

    Returns the storage key (used as feed.url when input_source='local'),
    plus filename/size metadata that the caller stores in feed.settings.localFile.
    For MISP, the upload must be a .zip/.tar(.gz) archive; relevant members
    (manifest.json, hashes.csv, per-event {uuid}.json) are extracted and stored
    individually under `<key>/<member>`.
    """
    if source_format not in {"misp", "csv", "json", "freetext"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported source_format for upload: {source_format}",
        )

    content = file.file.read()
    size = len(content)
    if size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty",
        )
    if size > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Uploaded file exceeds maximum allowed size ({MAX_UPLOAD_BYTES} bytes)",
        )

    from app.repositories.attachments import store_attachment

    key = f"{LOCAL_FILE_PREFIX}{uuid_lib.uuid4()}"

    if source_format == "misp":
        members = _extract_misp_archive(content, file.filename or "")
        for member_name, member_data in members.items():
            store_attachment(f"{key}/{member_name}", member_data)
    else:
        store_attachment(key, content)

    return {
        "key": key,
        "filename": file.filename or "",
        "size": size,
        "source_format": source_format,
    }


def _extract_misp_archive(content: bytes, filename: str) -> dict:
    name_lower = (filename or "").lower()
    if name_lower.endswith(".zip"):
        members = _extract_zip(content)
    elif (
        name_lower.endswith(".tar.gz")
        or name_lower.endswith(".tgz")
        or name_lower.endswith(".tar")
    ):
        members = _extract_tar(content)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MISP feed uploads must be a .zip or .tar(.gz) archive",
        )
    if "manifest.json" not in members:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MISP feed archive must contain manifest.json",
        )
    return members


def _extract_zip(content: bytes) -> dict:
    members = {}
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                inner_name = _normalize_misp_member_name(info.filename)
                if inner_name is None:
                    continue
                members[inner_name] = zf.read(info.filename)
    except zipfile.BadZipFile as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid zip archive: {e}",
        )
    return members


def _extract_tar(content: bytes) -> dict:
    members = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(content), mode="r:*") as tf:
            for info in tf:
                if not info.isfile():
                    continue
                inner_name = _normalize_misp_member_name(info.name)
                if inner_name is None:
                    continue
                fh = tf.extractfile(info)
                if fh is None:
                    continue
                members[inner_name] = fh.read()
    except tarfile.TarError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid tar archive: {e}",
        )
    return members


def _normalize_misp_member_name(path: str):
    if not path or ".." in path.split("/") or path.startswith("/"):
        return None
    base = os.path.basename(path)
    if not base:
        return None
    if base in ("manifest.json", "hashes.csv"):
        return base
    if base.endswith(".json"):
        return base
    return None


def fetch_csv_content_from_local(key: str) -> list:
    content = get_attachment(key).decode("utf-8")
    lines = content.splitlines()
    return [
        line for line in lines if line.strip() and not line.strip().startswith("#")
    ]


def fetch_json_content_from_local(key: str) -> str:
    return get_attachment(key).decode("utf-8")


def get_local_misp_manifest(key: str) -> dict:
    return json.loads(get_attachment(f"{key}/manifest.json").decode("utf-8"))


def get_local_misp_event(key: str, event_uuid: str) -> dict:
    return json.loads(get_attachment(f"{key}/{event_uuid}.json").decode("utf-8"))


def fetch_feed_event_by_uuid(feed, event_uuid):
    if getattr(feed, "input_source", "network") == "local":
        return get_local_misp_event(feed.url, event_uuid)

    url = f"{feed.url}/{event_uuid}.json"
    headers = build_feed_headers(feed)
    response = _download(url, headers)
    if response.status_code == 200:
        return response.json()
    else:
        raise HTTPException(
            status_code=response.status_code,
            detail=f"Failed to fetch event {event_uuid}: {_error_body(response, headers)}",
        )


def process_feed_event(
    db: Session,
    event_uuid: str,
    feed: feed_models.Feed,
    user: user_schemas.User,
):
    logging.info(f"Fetching event {feed.url}/{event_uuid}")
    event_raw = fetch_feed_event_by_uuid(feed, event_uuid)
    event = MISPEvent()
    event.load(event_raw)

    orgc = organisations_repository.get_or_create_organisation_from_feed(
        db, event.Orgc, user=user
    )

    local_event = events_repository.get_event_by_uuid(db, event_uuid)

    # TODO: process tag_id and tag_collection_id
    # TODO: process feed.sharing_group_id
    # TODO: apply feed rules (disable_correlation, unpublish_event)

    if local_event is None:

        local_event = events_repository.create_event_from_fetched_event(
            db, event, orgc, feed, user
        )

        sync_repository.create_pulled_event_tags(db, local_event, event.tags, user)

        sync_repository.create_pulled_event_reports(
            db, local_event.uuid, event.event_reports, user
        )

        # process objects
        sync_repository.create_pulled_event_objects(
            db, str(local_event.uuid), event.objects, user
        )

        # process attributes
        sync_repository.create_pulled_event_attributes(
            db, str(local_event.uuid), event.attributes, user
        )

        # process analyst data (notes, opinions, relationships)
        sync_repository.create_pulled_analyst_data(db, event, local_event.uuid, user)
    else:

        local_event = events_repository.update_event_from_fetched_event(
            db, event, orgc, feed, user
        )

        sync_repository.create_pulled_event_tags(db, local_event, event.tags, user)

        sync_repository.create_pulled_event_reports(
            db, local_event.uuid, event.event_reports, user
        )

        # process objects
        sync_repository.update_pulled_event_objects(
            db, str(local_event.uuid), event.objects, user
        )

        # process attributes
        sync_repository.update_pulled_event_attributes(
            db, str(local_event.uuid), event.attributes, user
        )

        # process analyst data (notes, opinions, relationships)
        sync_repository.create_pulled_analyst_data(db, event, local_event.uuid, user)

    db.commit()

    # The ingest owns the event's totals: the per attribute increments are
    # suppressed inside the bulk ingest context that wraps this call.
    events_repository.sync_event_counts(str(local_event.uuid))

    return {"result": "success", "message": "Event processed"}


def get_feed_manifest(feed):
    if getattr(feed, "input_source", "network") == "local":
        return _LocalManifestResponse(get_local_misp_manifest(feed.url))
    return _download(f"{feed.url}/manifest.json", build_feed_headers(feed))


class _LocalManifestResponse:
    """Adapter so callers can use the same .status_code / .json() interface as requests."""

    def __init__(self, manifest: dict):
        self.status_code = 200
        self._manifest = manifest
        self.text = ""

    def json(self):
        return self._manifest


def fetch_feed(db: Session, feed_id: int, user: user_schemas.User):
    logger.info("fetch feed id=%s job started", feed_id)

    db_feed = get_feed_by_id(db, feed_id=feed_id)

    if db_feed is None:
        raise Exception("Feed not found")

    if not db_feed.enabled:
        raise Exception("Feed is not enabled")

    if db_feed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    logger.info(f"Fetching feed {db_feed.id} {db_feed.name}")

    if db_feed.source_format == "misp":
        # TODO: check feed etag in redis cache
        req = get_feed_manifest(db_feed)

        if req.status_code == 200:
            manifest = req.json()

            # TODO: cache etag value in redis
            # etag = req.headers.get("etag")
            # logger.info(f"Fetching feed UUID {db_feed.uuid} ETag: {etag}")

            # filter feed events to fetch based on rules
            manifest = filter_feed_by_rules(db_feed.rules, manifest)

            feed_events_uuids = manifest.keys()

            local_feed_events = events_repository.get_events_by_uuids(
                db, feed_events_uuids
            )

            # filter out events that are already in the database and have the same or older timestamp
            skip_events = [
                str(event.uuid)
                for event in local_feed_events
                if event.timestamp >= manifest[str(event.uuid)]["timestamp"]
            ]

            feed_events_uuids = [
                uuid for uuid in feed_events_uuids if uuid not in skip_events
            ]

            # TODO: check if event is blocked by blocklist or feed rules (tags, orgs)

            # The feed's run (see services.ingest_runs) ingests them in batches.
            queued = tasks.start_ingest_drainers(
                "feed",
                db_feed.id,
                user.id,
                ingest_runs.add_events("feed", db_feed.id, feed_events_uuids),
            )
            if not queued:
                return {"result": "success", "message": "No new events to fetch"}

            return {
                "result": "success",
                "message": "%s events of feed id=%s queued for ingestion."
                % (queued, feed_id),
            }

        raise Exception(
            "Failed to fetch the feed manifest: HTTP %s" % req.status_code
        )

    # The other formats are ingested by a single task, which closes the run.
    if db_feed.source_format == "csv":
        tasks.fetch_csv_feed.delay(db_feed.id, user.id)

    if db_feed.source_format == "freetext":
        tasks.fetch_freetext_feed.delay(db_feed.id, user.id)

    if db_feed.source_format == "json":
        tasks.fetch_json_feed.delay(db_feed.id, user.id)

    logger.info("fetch feed id=%s ingestion task enqueued.", feed_id)
    return {
        "result": "success",
        "message": "Feed id=%s queued for ingestion." % feed_id,
    }


def filter_feed_by_rules(rules: dict, manifest: dict):
    # apply feed rules to filter manifest events
    if not rules or rules == {}:
        return manifest

    filtered_manifest = {}

    if "event_uuid" in rules:
        event_uuids_rule = (
            rules["event_uuid"]
            if isinstance(rules["event_uuid"], list)
            else [rules["event_uuid"]]
        )

    for uuid, event in manifest.items():
        # filter by event id
        if "event_uuid" in rules:
            if uuid not in event_uuids_rule:
                continue

        if "timestamp" in rules:
            try:
                timestamp_rule = int(rules["timestamp"])
            except ValueError:
                # Convert human-readable time formats (e.g., 30d, 1y) to a timestamp
                timestamp_rule = parse_human_readable_time(rules["timestamp"])

            if event["timestamp"] <= timestamp_rule:
                continue

        if "tags" in rules:
            event_tags = event.get("Tag", [])
            required_tags = (
                rules["tags"] if isinstance(rules["tags"], list) else [rules["tags"]]
            )
            if not any(
                tag
                in [
                    (
                        t.get("name", "")
                        if isinstance(t, dict)
                        else getattr(t, "name", "")
                    )
                    for t in event_tags
                ]
                for tag in required_tags
            ):
                continue

        if "orgs" in rules:
            event_org = event.get("Orgc", {}).get("name", "")
            required_orgs = (
                rules["orgs"] if isinstance(rules["orgs"], list) else [rules["orgs"]]
            )
            if event_org not in required_orgs:
                continue

        filtered_manifest[uuid] = event

    return filtered_manifest


def explore_misp_feed(db: Session, feed_id: int, page: int = 0, limit: int = 20):
    feed = get_feed_by_id(db, feed_id)
    if not feed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    if feed.source_format != "misp":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Feed is not a MISP feed",
        )

    req = get_feed_manifest(feed)
    if req.status_code != 200:
        raise HTTPException(
            status_code=req.status_code,
            detail=f"Failed to fetch feed manifest: {_error_body(req, feed.headers)}",
        )

    manifest = req.json()
    total = len(manifest)

    filtered_manifest = filter_feed_by_rules(feed.rules, manifest)
    total_filtered = len(filtered_manifest)

    items = list(filtered_manifest.items())
    page_items = items[page * limit : (page + 1) * limit]

    local = _local_copies(feed.id, page_items)
    events = [
        {"uuid": uuid, **event_data, "local": local.get(uuid)}
        for uuid, event_data in page_items
    ]

    return {
        "events": events,
        "total": total,
        "total_filtered": total_filtered,
        "ingested": _count_ingested(feed.id, list(filtered_manifest)),
        "page": page,
        "limit": limit,
    }


def get_feed_events(feed_id: int, limit: int = 10) -> dict:
    """The local events ingested from a feed, the most recently ingested first.

    Events ingested before created_at was recorded come last, newest first.
    """
    response = get_opensearch_client().search(
        index="misp-events",
        body={
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"source.type": "feed"}},
                        {"term": {"source.id": feed_id}},
                    ],
                    "must_not": [{"term": {"deleted": True}}],
                }
            },
            "sort": [
                {"created_at": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
                {"timestamp": {"order": "desc"}},
            ],
            "size": limit,
            "track_total_hits": True,
            "_source": [
                "uuid",
                "info",
                "date",
                "timestamp",
                "created_at",
                "attribute_count",
                "published",
            ],
        },
    )
    hits = response["hits"]
    return {
        "total": hits["total"]["value"],
        "events": [hit["_source"] for hit in hits["hits"]],
    }


# Event ids per OpenSearch ids query when counting a manifest's ingested events.
INGESTED_COUNT_CHUNK = 10000


def _from_feed_query(feed_id: int, event_uuids: list) -> dict:
    return {
        "bool": {
            "filter": [
                {"ids": {"values": event_uuids}},
                {"term": {"source.type": "feed"}},
                {"term": {"source.id": feed_id}},
            ],
            "must_not": [{"term": {"deleted": True}}],
        }
    }


def _local_copies(feed_id: int, manifest_items: list) -> dict:
    """The local copy of each of a manifest page's events, by uuid: where it
    came from, and whether the feed has a newer version of it."""
    if not manifest_items:
        return {}
    try:
        response = get_opensearch_client().mget(
            index="misp-events",
            body={"ids": [uuid for uuid, _ in manifest_items]},
            _source_includes=["timestamp", "source", "deleted"],
        )
    except Exception as e:
        logging.warning("Could not look up the local copies of feed events: %s", e)
        return {}

    remote_timestamps = {
        uuid: int(event_data.get("timestamp") or 0)
        for uuid, event_data in manifest_items
    }
    local = {}
    for doc in response.get("docs", []):
        source = doc.get("_source")
        if not doc.get("found") or not source or source.get("deleted"):
            continue
        origin = source.get("source") or {}
        local[doc["_id"]] = {
            "source": origin,
            "from_feed": origin.get("type") == "feed" and origin.get("id") == feed_id,
            "timestamp": source.get("timestamp"),
            "outdated": remote_timestamps[doc["_id"]] > int(source.get("timestamp") or 0),
        }
    return local


def _count_ingested(feed_id: int, event_uuids: list):
    """How many of a manifest's events were ingested from this feed (None when
    OpenSearch can't tell)."""
    count = 0
    try:
        for start in range(0, len(event_uuids), INGESTED_COUNT_CHUNK):
            chunk = event_uuids[start : start + INGESTED_COUNT_CHUNK]
            count += get_opensearch_client().count(
                index="misp-events", body={"query": _from_feed_query(feed_id, chunk)}
            )["count"]
    except Exception as e:
        logging.warning("Could not count the ingested feed events: %s", e)
        return None
    return count


def explore_misp_feed_event(db: Session, feed_id: int, event_uuid: str):
    feed = get_feed_by_id(db, feed_id)
    if not feed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    return fetch_feed_event_by_uuid(feed, event_uuid)


def fetch_single_feed_event(db: Session, feed_id: int, event_uuid: str, user):
    feed = get_feed_by_id(db, feed_id)
    if not feed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Feed not found"
        )

    result = tasks.fetch_feed_event.delay(event_uuid, feed_id, user.id)
    return {"task": {"id": result.id, "name": "fetch_feed_event", "status": result.status}}


def test_misp_feed_connection(db: Session, feed: feed_schemas.FeedConnectionTest):
    db_feed = get_feed_by_id(db, feed.feed_id) if feed.feed_id is not None else None
    feed.headers = _resolve_headers(db_feed, feed.headers, feed.url, feed.input_source)
    try:
        response = get_feed_manifest(feed)
        if response.status_code == 200:
            manifest = response.json()

            total_events = len(manifest)

            # apply feed rules to filter manifest events
            filtered_manifest = filter_feed_by_rules(feed.rules, manifest)
            total_filtered_events = len(filtered_manifest)

            return {
                "result": "success",
                "message": "Connection successful",
                "total_events": total_events,
                "total_filtered_events": total_filtered_events,
            }
        else:
            raise HTTPException(
                status_code=response.status_code,
                detail=f"Failed to connect to feed: {_error_body(response, feed.headers)}",
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to connect to feed: {str(e)}",
        )


def process_csv_feed_row_to_attribute(row: list, settings: dict):

    type_mappings = {}

    if (
        settings["csvConfig"]["attribute"]["type"]["mappings"]
        and settings["csvConfig"]["attribute"]["type"]["strategy"] == "column"
    ):
        for mapping in settings["csvConfig"]["attribute"]["type"]["mappings"]:
            type_mappings[mapping["from"]] = mapping["to"]

    if settings["csvConfig"]["mode"] == "attribute":
        # value extraction
        if settings["csvConfig"]["attribute"]["value_column"] is None:
            return {
                "value": None,
                "type": None,
                "error": "Value column index is not defined in settings",
            }

        value_column_index = settings["csvConfig"]["attribute"]["value_column"]
        if value_column_index >= len(row):
            return {
                "value": None,
                "type": None,
                "error": f"Value column index {value_column_index} out of range for row with {len(row)} columns",
            }

        value = row[value_column_index]

        # type extraction
        if settings["csvConfig"]["attribute"]["type"]["strategy"] == "fixed":
            type_value = settings["csvConfig"]["attribute"]["type"]["value"]
        elif settings["csvConfig"]["attribute"]["type"]["strategy"] == "column":
            type_column_index = settings["csvConfig"]["attribute"]["type"]["column"]
            if type_column_index is None:
                return {
                    "value": value,
                    "type": None,
                    "error": "Type column index is not defined in settings",
                }

            if type_column_index >= len(row):
                return {"value": value, "type": None}
            type_value = row[type_column_index]

            if type_value in type_mappings:
                type_value = type_mappings[type_value]

            if type_value not in attribute_schemas.AttributeType.__members__.values():
                return {
                    "value": value,
                    "type": None,
                    "error": f"Type value '{type_value}' is not a valid attribute type",
                }

        attribute = {"value": value, "type": type_value}

        # timestamp extraction
        if settings["csvConfig"]["attribute"]["properties"]["timestamp"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["timestamp"][
                    "strategy"
                ]
                == "fixed"
            ):
                attribute["timestamp"] = settings["csvConfig"]["attribute"][
                    "properties"
                ]["timestamp"]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["timestamp"][
                    "strategy"
                ]
                == "column"
            ):
                timestamp_column_index = settings["csvConfig"]["attribute"][
                    "properties"
                ]["timestamp"]["column"]
                if timestamp_column_index is not None and timestamp_column_index < len(
                    row
                ):
                    attribute["timestamp"] = row[timestamp_column_index]
                else:
                    attribute["timestamp"] = None
        else:
            raise ValueError(
                f"Unsupported type strategy: {settings['csvConfig']['attribute']['type']['strategy']}"
            )

        # to_ids extraction
        if settings["csvConfig"]["attribute"]["properties"]["to_ids"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["to_ids"]["strategy"]
                == "fixed"
            ):
                attribute["to_ids"] = settings["csvConfig"]["attribute"]["properties"][
                    "to_ids"
                ]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["to_ids"]["strategy"]
                == "column"
            ):
                to_ids_column_index = settings["csvConfig"]["attribute"]["properties"][
                    "to_ids"
                ]["column"]
                if to_ids_column_index is not None and to_ids_column_index < len(row):
                    attribute["to_ids"] = str(
                        row[to_ids_column_index]
                    ).strip().lower() in ["yes", "1", "true"]
                else:
                    attribute["to_ids"] = False

        # tags extraction
        if settings["csvConfig"]["attribute"]["properties"]["tags"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["tags"]["strategy"]
                == "fixed"
            ):
                attribute["tags"] = settings["csvConfig"]["attribute"]["properties"][
                    "tags"
                ]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["tags"]["strategy"]
                == "column"
            ):
                tags_column_index = settings["csvConfig"]["attribute"]["properties"][
                    "tags"
                ]["column"]
                if tags_column_index is not None and tags_column_index < len(row):
                    attribute["tags"] = [
                        tag.strip() for tag in row[tags_column_index].split(",")
                    ]
                else:
                    attribute["tags"] = []

        # comment extraction
        if settings["csvConfig"]["attribute"]["properties"]["comment"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["comment"]["strategy"]
                == "fixed"
            ):
                attribute["comment"] = settings["csvConfig"]["attribute"]["properties"][
                    "comment"
                ]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["comment"]["strategy"]
                == "column"
            ):
                comment_column_index = settings["csvConfig"]["attribute"]["properties"][
                    "comment"
                ]["column"]
                if comment_column_index is not None and comment_column_index < len(row):
                    attribute["comment"] = row[comment_column_index]
                else:
                    attribute["comment"] = ""

        # first_seen extraction
        if settings["csvConfig"]["attribute"]["properties"]["first_seen"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["first_seen"][
                    "strategy"
                ]
                == "fixed"
            ):
                attribute["first_seen"] = settings["csvConfig"]["attribute"][
                    "properties"
                ]["first_seen"]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["first_seen"][
                    "strategy"
                ]
                == "column"
            ):
                first_seen_column_index = settings["csvConfig"]["attribute"][
                    "properties"
                ]["first_seen"]["column"]
                if (
                    first_seen_column_index is not None
                    and first_seen_column_index < len(row)
                ):
                    attribute["first_seen"] = row[first_seen_column_index]
                else:
                    attribute["first_seen"] = None

        # last_seen extraction
        if settings["csvConfig"]["attribute"]["properties"]["last_seen"] is not None:
            if (
                settings["csvConfig"]["attribute"]["properties"]["last_seen"][
                    "strategy"
                ]
                == "fixed"
            ):
                attribute["last_seen"] = settings["csvConfig"]["attribute"][
                    "properties"
                ]["last_seen"]["value"]

            if (
                settings["csvConfig"]["attribute"]["properties"]["last_seen"][
                    "strategy"
                ]
                == "column"
            ):
                last_seen_column_index = settings["csvConfig"]["attribute"][
                    "properties"
                ]["last_seen"]["column"]
                if last_seen_column_index is not None and last_seen_column_index < len(
                    row
                ):
                    attribute["last_seen"] = row[last_seen_column_index]
                else:
                    attribute["last_seen"] = None

        return attribute

    elif settings["csvConfig"]["mode"] == "object":
        raise NotImplementedError("Object mode is not yet implemented")
    else:
        raise ValueError(f"Unsupported CSV mode: {settings['csvConfig']['mode']}")


def process_csv_feed_row(row: list, settings: dict):
    if settings["csvConfig"]["mode"] == "attribute":
        return process_csv_feed_row_to_attribute(row, settings)
    elif settings["csvConfig"]["mode"] == "object":
        raise NotImplementedError("Object mode is not yet implemented")
    else:
        raise ValueError(f"Unsupported CSV mode: {settings['csvConfig']['mode']}")


def fetch_csv_content_from_network(url: str, extra_headers: dict = None) -> list:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    try:
        response = _download(url, headers)
        if response.status_code == 200:
            content = response.content.decode("utf-8")
            lines = content.splitlines()
            return [
                line
                for line in lines
                if line.strip() and not line.strip().startswith("#")
            ]
        else:
            raise HTTPException(
                status_code=response.status_code,
                detail=f"Failed to fetch CSV feed: {_error_body(response, headers)}",
            )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to fetch CSV feed: {str(e)}",
        )


def preview_csv_feed(settings: dict = None, limit: int = 5):
    if not settings or "csvConfig" not in (settings.get("settings") or {}):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing CSV configuration in preview request",
        )
    if settings["input_source"] == "network":
        lines = fetch_csv_content_from_network(settings["url"])
    elif settings["input_source"] == "local":
        if not settings.get("url"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing local file key for CSV preview",
            )
        lines = fetch_csv_content_from_local(settings["url"])
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid input_source for CSV preview",
        )

    has_header = csv_feed_has_header(settings["settings"])

    # One extra line when there is a header, so the preview still shows `limit`
    # data rows rather than spending one of them on the header.
    preview_lines = lines[: limit + 1] if has_header else lines[:limit]
    parsed_preview_lines = parse_csv_feed_lines(settings["settings"], preview_lines)

    # `rows` keeps the header: the feed wizard reads rows[0] to label the
    # columns and slices it off itself. Only `preview` -- what would actually be
    # imported -- skips it, the same way the ingestion task does.
    processed_preview = [
        process_csv_feed_row(row, settings["settings"])
        for row in (parsed_preview_lines[1:] if has_header else parsed_preview_lines)
    ]

    return {
        "result": "success",
        "rows": parsed_preview_lines,
        "preview": processed_preview,
    }


def csv_feed_has_header(settings: dict) -> bool:
    """True when the CSV config marks the first parsed row as a header line.

    Shared by the preview endpoint and the ingestion task so the two cannot
    disagree about whether row 0 is data.
    """
    return bool(settings["csvConfig"].get("header", False))


def parse_csv_feed_lines(settings, preview_lines):
    csv_reader = csv.reader(
        preview_lines,
        delimiter=settings["csvConfig"]["delimiter"],
    )
    parsed_preview = [[cell.strip() for cell in row] for row in csv_reader]
    return parsed_preview


def _feed_import_label(db_feed: feed_models.Feed) -> str:
    return "%s Feed Import" % db_feed.source_format.upper()


def get_or_create_feed_event(
    db: Session, db_feed: feed_models.Feed, user: user_schemas.User
):
    label = _feed_import_label(db_feed)
    if db_feed.fixed_event:
        if db_feed.event_uuid is None:
            os_event = _create_feed_event(db, db_feed, user, label)
            db_feed.event_uuid = str(os_event.uuid)
            db.commit()
            db.refresh(db_feed)
        else:
            os_event = events_repository.get_event_from_opensearch(db_feed.event_uuid)

            if os_event is None or os_event.deleted:
                os_event = _create_feed_event(db, db_feed, user, label)
                db_feed.event_uuid = str(os_event.uuid)
                db.commit()
                db.refresh(db_feed)
    else:
        os_event = events_repository.create_event(
            db,
            event_schemas.EventCreate(
                info="%s: %s - %s" % (label, db_feed.name, datetime.now().isoformat()),
                analysis=event_models.AnalysisLevel.INITIAL,
                threat_level=event_models.ThreatLevel.UNDEFINED,
                distribution=db_feed.distribution,
                user_id=user.id,
                org_id=user.org_id,
            ),
            source=events_repository.event_source("feed", db_feed.id, db_feed.name),
        )

    return os_event


def _create_feed_event(db, db_feed, user, label: str):
    return events_repository.create_event(
        db,
        event_schemas.EventCreate(
            info="%s: %s" % (label, db_feed.name),
            analysis=event_models.AnalysisLevel.INITIAL,
            threat_level=event_models.ThreatLevel.UNDEFINED,
            distribution=db_feed.distribution,
            user_id=user.id,
            org_id=user.org_id,
        ),
        source=events_repository.event_source("feed", db_feed.id, db_feed.name),
    )


def get_json_path(obj, path: str):
    """Traverse a dot-notation path on a nested dict, returning None if any key is missing."""
    if not path:
        return obj
    for key in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(key)
        else:
            return None
    return obj


def fetch_json_content_from_network(url: str, extra_headers: dict = None) -> str:
    """Fetch raw text content from a URL for JSON/NDJSON feeds."""
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    try:
        response = _download(url, headers)
        if response.status_code == 200:
            return response.content.decode("utf-8")
        else:
            raise HTTPException(
                status_code=response.status_code,
                detail=f"Failed to fetch JSON feed: {_error_body(response, headers)}",
            )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to fetch JSON feed: {str(e)}",
        )


def parse_json_feed_items(content: str, json_cfg: dict) -> list:
    """Parse raw text content into a list of JSON objects based on the configured format."""
    fmt = json_cfg.get("format", "array")
    items_path = json_cfg.get("items_path") or ""

    if fmt == "ndjson":
        items = []
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
            except (json.JSONDecodeError, ValueError):
                continue
        return items

    try:
        data = json.loads(content)
    except (json.JSONDecodeError, ValueError) as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to parse JSON: {e}",
        )

    node = get_json_path(data, items_path)

    if isinstance(node, list):
        return node
    elif isinstance(node, dict):
        return [node]
    elif node is None:
        path_desc = f" at path '{items_path}'" if items_path else ""
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"No data found{path_desc}",
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Expected array or object at path '{items_path}', got {type(node).__name__}",
        )


def process_json_item_to_attribute(item, settings: dict):
    cfg = settings["jsonConfig"]["attribute"]
    value_path = cfg.get("value") or ""

    if not isinstance(item, dict):
        # Primitive item (string, number) — use directly when no path is configured
        if value_path:
            return {
                "value": None,
                "type": None,
                "error": f"Cannot traverse path '{value_path}' on a non-object item",
            }
        value = str(item)
    else:
        value = get_json_path(item, value_path)
        if value is None:
            return {
                "value": None,
                "type": None,
                "error": f"Field '{value_path}' not found in item",
            }
        value = str(value)

    type_cfg = cfg.get("type") or {}
    if type_cfg.get("strategy") == "fixed":
        type_value = type_cfg.get("value")
    elif type_cfg.get("strategy") == "field":
        raw_type = get_json_path(item, type_cfg.get("field") or "")
        if raw_type is None:
            return {
                "value": value,
                "type": None,
                "error": f"Type field '{type_cfg.get('field')}' not found in item",
            }
        type_value = str(raw_type)
        for mapping in type_cfg.get("mappings") or []:
            if mapping.get("from") == type_value:
                type_value = mapping.get("to")
                break
    else:
        type_value = None

    attribute = {"value": value, "type": type_value}

    for prop in ("comment", "to_ids", "tags"):
        prop_cfg = (cfg.get("properties") or {}).get(prop)
        if prop_cfg is None:
            continue
        if prop_cfg.get("strategy") == "fixed":
            attribute[prop] = prop_cfg.get("value")
        elif prop_cfg.get("strategy") == "field":
            raw = get_json_path(item, prop_cfg.get("field") or "")
            if prop == "to_ids":
                attribute[prop] = str(raw).strip().lower() in ["yes", "1", "true"] if raw is not None else False
            elif prop == "tags":
                if isinstance(raw, list):
                    attribute[prop] = [str(t) for t in raw]
                elif raw is not None:
                    attribute[prop] = [t.strip() for t in str(raw).split(",")]
                else:
                    attribute[prop] = []
            else:
                attribute[prop] = str(raw) if raw is not None else ""

    return attribute


def preview_json_feed(settings: dict = None, limit: int = 5):
    input_source = (settings or {}).get("input_source")
    if input_source == "network":
        content = fetch_json_content_from_network(settings["url"])
    elif input_source == "local":
        if not settings.get("url"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing local file key for JSON preview",
            )
        content = fetch_json_content_from_local(settings["url"])
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid input_source for JSON preview",
        )

    json_cfg = (settings.get("settings") or {}).get("jsonConfig") or {}
    items = parse_json_feed_items(content, json_cfg)

    preview_items = items[:limit]
    nested_settings = settings.get("settings") or {}
    processed = [
        process_json_item_to_attribute(item, nested_settings)
        for item in preview_items
    ]

    return {"result": "success", "items": preview_items, "preview": processed}


def parse_human_readable_time(time_str):
    unit = time_str[-1]
    value = int(time_str[:-1])
    now = datetime.now()
    if unit == "d":
        return int((now - timedelta(days=value)).timestamp())
    elif unit == "h":
        return int((now - timedelta(hours=value)).timestamp())
    elif unit == "y":
        return int((now - timedelta(days=value * 365)).timestamp())
    else:
        raise ValueError(f"Unsupported time format: {time_str}")
