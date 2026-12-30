import hashlib
import json
import logging
import tempfile
import time
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from fastapi_pagination.ext.sqlalchemy import paginate
from opensearchpy import helpers as opensearch_helpers
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import export as export_models
from app.schemas import export as export_schemas
from app.services.exports import converters
from app.services.exports_storage import \
    delete_export as delete_export_artifact
from app.services.exports_storage import store_export, store_export_file
from app.services.opensearch import get_opensearch_client
from app.services.runtime_settings import RuntimeSettings

logger = logging.getLogger(__name__)

# The redbeat task that a recurring export schedule fires.
EXPORT_TASK_NAME = "app.worker.tasks.run_export"


def _build_interval(schedule: dict):
    """Translate a stored schedule dict into a celery beat schedule."""
    from celery.schedules import crontab
    from celery.schedules import schedule as celery_schedule

    if schedule.get("type") == "crontab":
        return crontab(
            minute=schedule.get("minute", "*"),
            hour=schedule.get("hour", "*"),
            day_of_week=schedule.get("day_of_week", "*"),
            day_of_month=schedule.get("day_of_month", "*"),
            month_of_year=schedule.get("month_of_year", "*"),
        )
    return celery_schedule(int(schedule.get("every")))


def _register_export_schedule(db_export: export_models.Export) -> str:
    """Create or replace the redbeat entry for a recurring export.

    Reuses the row's existing ``scheduled_task_name`` so updates replace the
    same entry. Returns the entry name to persist on the row.
    """
    from redbeat import RedBeatSchedulerEntry

    from app.worker.tasks import celery_app

    name = db_export.scheduled_task_name or str(uuid4())
    entry = RedBeatSchedulerEntry(
        name,
        EXPORT_TASK_NAME,
        _build_interval(db_export.schedule),
        args=[db_export.id],
        kwargs={},
        app=celery_app,
        enabled=db_export.schedule_enabled,
    )
    entry.save()
    return name


def _unregister_export_schedule(name: str) -> None:
    """Best-effort removal of an export's redbeat entry."""
    if not name:
        return
    from redbeat import RedBeatSchedulerEntry

    from app.worker.tasks import celery_app

    try:
        RedBeatSchedulerEntry.from_key(f"redbeat:{name}", app=celery_app).delete()
    except Exception as e:
        logger.warning("Failed to remove export schedule %s: %s", name, e)

INDEX_MAP = {
    "attributes": "misp-attributes",
    "events": "misp-events",
    # One record per type + value (see app.repositories.indicators).
    "indicators": "misp-indicators",
}

# Safety cap so a broad query can't exhaust worker memory.
MAX_EXPORT_RECORDS = 100_000

# Streamed formats are written to a temporary file that stays in memory up to
# this size and spills to disk beyond it.
SPOOL_MAX_BYTES = 16 * 1024 * 1024
# Deltas kept per incremental export when the runtime setting is unset.
DEFAULT_DELTA_RETENTION = 96


def get_exports(
    db: Session, user_id: int, params: export_schemas.ExportQueryParams = None
):
    query = select(export_models.Export).where(export_models.Export.user_id == user_id)
    if params and params.filter:
        query = query.where(export_models.Export.name.ilike(f"%{params.filter}%"))
    query = query.order_by(export_models.Export.created_at.desc())
    return paginate(db, query)


def get_export_by_id(db: Session, export_id: int, user_id: int) -> export_models.Export:
    return db.scalars(
        select(export_models.Export)
        .where(
            export_models.Export.id == export_id,
            export_models.Export.user_id == user_id,
        )
        .limit(1)
    ).first()


def _check_profile(db: Session, export: export_schemas.ExportCreate) -> None:
    from fastapi import HTTPException, status

    from app.repositories import detection_profiles

    if export.profile_id is None:
        return
    profile = detection_profiles.get_profile(db, export.profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Detection profile not found")
    if export.incremental and profile.granularity != "indicators":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "an incremental profile feed needs a profile of indicators: "
            "removals are an indicator's",
        )


def create_export(
    db: Session, export: export_schemas.ExportCreate, user_id: int
) -> export_models.Export:
    _check_profile(db, export)
    db_export = export_models.Export(
        **export.model_dump(),
        user_id=user_id,
        status="queued",
        created_at=datetime.now(timezone.utc),
    )
    db.add(db_export)
    db.commit()
    db.refresh(db_export)

    if db_export.schedule:
        db_export.scheduled_task_name = _register_export_schedule(db_export)
        db.commit()
        db.refresh(db_export)

    return db_export


def update_export_schedule(
    db: Session,
    export_id: int,
    user_id: int,
    payload: export_schemas.ExportScheduleUpdate,
) -> export_models.Export:
    """Set, change, pause/resume, or clear an export's recurring schedule."""
    db_export = get_export_by_id(db, export_id, user_id)
    if db_export is None:
        return None

    # schedule explicitly set to null -> unschedule.
    if "schedule" in payload.model_fields_set and payload.schedule is None:
        _unregister_export_schedule(db_export.scheduled_task_name)
        db_export.schedule = None
        db_export.scheduled_task_name = None
        db_export.schedule_enabled = False
        db.commit()
        db.refresh(db_export)
        return db_export

    if payload.schedule is not None:
        db_export.schedule = payload.schedule.model_dump()
    if payload.schedule_enabled is not None:
        db_export.schedule_enabled = payload.schedule_enabled

    if db_export.schedule:
        db_export.scheduled_task_name = _register_export_schedule(db_export)

    db.commit()
    db.refresh(db_export)
    return db_export


class ExportBusy(Exception):
    """The export is running: its parameters can't change under it."""


def update_export(
    db: Session,
    export_id: int,
    user_id: int,
    payload: export_schemas.ExportUpdate,
) -> tuple[Optional[export_models.Export], bool]:
    """Rename an export or change what it holds.

    Returns the export (None when not found) and whether it has to re-run.
    A rename alone keeps everything. Changing what it holds discards the
    artifact and, for an incremental export, its deltas and cursor: they
    describe the old parameters. The next run starts a new base, and a feed
    consumer still at an old cursor is sent back to the full feed.

    Raises pydantic.ValidationError when the result isn't a valid export,
    and ExportBusy when content changes while a run is in progress.
    """
    db_export = get_export_by_id(db, export_id, user_id)
    if db_export is None:
        return None, False

    current = {
        field: getattr(db_export, field)
        for field in export_schemas.ExportBase.model_fields
    }
    changes = payload.model_dump(exclude_unset=True)
    merged_values = {**current, **changes}
    content_changed = False

    if any(field in changes for field in export_schemas.CONTENT_FIELDS):
        # Same rules as a new export, applied to the result of the edit.
        merged = export_schemas.ExportCreate(**merged_values)
        merged_values = merged.model_dump(include=set(current))
        # Compared in the same normalised form, so re-sending what is stored
        # (or a value the rules would drop anyway) isn't a change.
        stored = _normalised(current)
        content_changed = any(
            merged_values[field] != stored[field]
            for field in export_schemas.CONTENT_FIELDS
        )

    if content_changed:
        if db_export.status == "running":
            raise ExportBusy("the export is running; edit it once the run has finished")
        _check_profile(db, merged)

    db_export.name = merged_values["name"]
    if content_changed:
        for field in export_schemas.CONTENT_FIELDS:
            setattr(db_export, field, merged_values[field])
        _discard_output(db, db_export)
        db_export.status = "queued"
        db_export.error = None

    db.commit()
    db.refresh(db_export)
    return db_export, content_changed


def _normalised(values: dict) -> dict:
    """Stored parameters as the export rules would write them today; as stored
    when a row predates a rule it now breaks."""
    try:
        return export_schemas.ExportCreate(**values).model_dump(include=set(values))
    except ValidationError:
        return values


def _discard_output(db: Session, db_export: export_models.Export) -> None:
    """Drop what the export's previous parameters produced."""
    if db_export.storage_key:
        delete_export_artifact(db_export.storage_key)
    for delta in _deltas(db, db_export.id):
        delete_export_artifact(delta.storage_key)
        db.delete(delta)
    db_export.storage_key = None
    db_export.file_size = None
    db_export.record_count = None
    db_export.checksum = None
    db_export.cursor = None


def requeue_export(
    db: Session, export_id: int, user_id: int
) -> export_models.Export:
    """Reset an existing export to ``queued`` so it can be re-run in place."""
    db_export = get_export_by_id(db, export_id, user_id)
    if db_export is None:
        return None
    db_export.status = "queued"
    db_export.error = None
    db.commit()
    db.refresh(db_export)
    return db_export


def set_celery_task_id(db: Session, export_id: int, task_id: str) -> None:
    db_export = db.scalars(
        select(export_models.Export)
        .where(export_models.Export.id == export_id)
        .limit(1)
    ).first()
    if db_export is not None:
        db_export.celery_task_id = task_id
        db.commit()


def delete_export(db: Session, export_id: int, user_id: int):
    db_export = get_export_by_id(db, export_id, user_id)
    if not db_export:
        return None
    if db_export.scheduled_task_name:
        _unregister_export_schedule(db_export.scheduled_task_name)
    if db_export.storage_key:
        delete_export_artifact(db_export.storage_key)
    for delta in _deltas(db, db_export.id):
        delete_export_artifact(delta.storage_key)
    db.delete(db_export)
    db.commit()
    return {"status": "success"}


def _fetch_hits(index: str, query: str) -> list[dict]:
    """Scan all documents matching the query_string, capped at MAX_EXPORT_RECORDS."""
    client = get_opensearch_client()
    body = {"query": {"query_string": {"query": query}}}
    hits: list[dict] = []
    for doc in opensearch_helpers.scan(
        client=client,
        index=index,
        query=body,
        scroll="2m",
        size=500,
    ):
        source = doc.get("_source")
        if source is None:
            continue
        # Skip soft-deleted documents — they shouldn't appear in exports.
        if source.get("deleted"):
            continue
        hits.append(source)
        if len(hits) >= MAX_EXPORT_RECORDS:
            logger.warning(
                "Export hit the %s record cap; results truncated.",
                MAX_EXPORT_RECORDS,
            )
            break
    return hits


def _to_misp_json(
    db: Session,
    hits: list[dict],
    index_target: str,
    name: str,
    distribution: int = None,
):
    """Serialize all matching attributes into a single MISP event.

    Every matching attribute is collected into one synthetic MISP event named
    after the export — even when the attributes originate from different
    misp-workbench events. The event is rendered with ``Event.to_misp_format()``
    (the same serializer used to push events to a remote MISP server), so the
    output matches MISP's event API shape (``{"Event": {...}}``).
    """
    import json

    from app.schemas import attribute as attribute_schemas
    from app.schemas import event as event_schemas

    attributes: list = []
    if index_target == "events":
        # Pull the full events (with their attributes) and flatten them.
        from app.repositories import events as events_repository

        raw_uuids = [h.get("uuid") for h in hits]
        ordered_uuids, seen = [], set()
        for u in raw_uuids:
            if u and u not in seen:
                seen.add(u)
                ordered_uuids.append(u)
        for start in range(0, len(ordered_uuids), 1000):
            chunk = ordered_uuids[start : start + 1000]
            for event in events_repository.get_events_by_uuids(db, chunk):
                attributes.extend(event.attributes)
    else:
        for source in hits:
            try:
                attributes.append(attribute_schemas.Attribute.model_validate(source))
            except Exception as e:  # skip malformed rows
                logger.warning("Skipping attribute in MISP export: %s", e)

    misp_event = event_schemas.Event(
        info=name,
        timestamp=int(datetime.now(timezone.utc).timestamp()),
        distribution=distribution,
        disable_correlation=False,
        attributes=attributes,
    )

    payload = misp_event.to_misp_format()

    # Strip identifiers so importing the file always creates fresh records
    # rather than colliding with existing event/attribute uuids.
    def _strip_ids(obj: dict) -> None:
        obj.pop("uuid", None)
        obj.pop("id", None)

    # first_seen/last_seen are stored as epoch seconds; MISP serializes them as
    # microsecond-precision ISO-8601 strings (e.g. "2026-06-19T00:00:00.000000+00:00").
    def _format_seen(obj: dict) -> None:
        for field in ("first_seen", "last_seen"):
            value = obj.get(field)
            if value is None:
                continue
            try:
                obj[field] = datetime.fromtimestamp(
                    int(value), tz=timezone.utc
                ).isoformat(timespec="microseconds")
            except (ValueError, TypeError, OverflowError) as exc:
                logger.debug(
                    "Unable to format %s value %r as timestamp in MISP export: %s",
                    field,
                    value,
                    exc,
                )

    event = payload.get("Event", {})
    _strip_ids(event)
    for attribute in event.get("Attribute", []):
        _strip_ids(attribute)
        _format_seen(attribute)
    for misp_object in event.get("Object", []):
        _strip_ids(misp_object)
        _format_seen(misp_object)
        for attribute in misp_object.get("Attribute", []):
            _strip_ids(attribute)
            _format_seen(attribute)

    # Drop keys with null values so the exported MISP JSON stays compact.
    def _drop_nulls(obj):
        if isinstance(obj, dict):
            return {k: _drop_nulls(v) for k, v in obj.items() if v is not None}
        if isinstance(obj, list):
            return [_drop_nulls(v) for v in obj]
        return obj

    payload = _drop_nulls(payload)

    content = json.dumps(payload, default=str, indent=2).encode("utf-8")
    return content, "json", "application/json", len(attributes)


def _deltas(db: Session, export_id: int) -> list[export_models.ExportDelta]:
    return db.scalars(
        select(export_models.ExportDelta)
        .where(export_models.ExportDelta.export_id == export_id)
        .order_by(export_models.ExportDelta.seq.asc())
    ).all()


def get_feed_deltas(
    db: Session, db_export: export_models.Export, since: int
) -> Optional[list[export_models.ExportDelta]]:
    """The deltas a consumer at cursor ``since`` needs to catch up, oldest first.

    An empty list means it is current. None means it is further behind than
    the retained deltas reach and has to start over from the full artifact.
    """
    pending = [d for d in _deltas(db, db_export.id) if d.until > since]
    if pending and pending[0].since > since:
        return None
    # Behind the cursor with no delta reaching back to it: the deltas that
    # would were pruned or discarded (an edit changed what the export holds),
    # so "nothing new" would be a lie.
    if not pending and db_export.cursor is not None and since < db_export.cursor:
        return None
    return pending


def _feed_query(
    query: str, since: Optional[int] = None, enforce_warninglist: bool = False
) -> dict:
    """The export's query_string, as a full snapshot or as a delta.

    A full artifact holds live documents only, without warninglisted ones when
    enforced. A delta holds every attribute written at or after ``since``
    (``updated_at`` is stamped by the ingest pipeline on every write),
    soft-deleted ones included as tombstones and warninglisted ones with their
    ``warninglist_hits``, so consumers can drop both.
    """
    base = {"query_string": {"query": query}}
    if since is None:
        must_not: list = [{"term": {"deleted": True}}]
        if enforce_warninglist:
            from app.repositories.warninglists import WARNINGLISTED

            must_not.append(WARNINGLISTED)
        return {"bool": {"must": [base], "must_not": must_not}}
    return {
        "bool": {
            "must": [base],
            "filter": [
                {"range": {"updated_at": {"gte": since, "format": "epoch_second"}}}
            ],
        }
    }


def _stream_to_storage(
    index: str, query: dict, fmt: str, key: str, export=None, options=None
):
    """Stream matching documents in ``fmt`` straight into storage.

    Reuses the streaming exporter (point-in-time paging, no record cap), so
    memory stays flat however large the artifact. ``export`` is a prepared
    export to stream instead of ``index`` and ``query`` (profile exports).
    ``options`` are a detection format's (see detection_formats).
    Returns ``(stored_key, size, record_count, sha256)``.
    """
    from app.repositories import stream_exports
    from app.services.exports import detection_formats

    export = export or stream_exports.PreparedExport(
        index=index,
        format=fmt,
        query=query,
        export_timestamp=int(time.time()),
        etag="",
        last_modified=None,
        client=get_opensearch_client(),
        options=options,
    )
    digest = hashlib.sha256()
    size = 0
    records = 0
    with tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX_BYTES) as tmp:
        for chunk in stream_exports.stream(export):
            data = chunk.encode("utf-8")
            digest.update(data)
            size += len(data)
            # The streamed formats are one record per line, after the
            # detection formats' header (Zeek's #fields, a zone's SOA and NS).
            records += data.count(b"\n")
            tmp.write(data)
        stored_key = store_export_file(key, tmp)
    writer = detection_formats.writer(fmt)
    if writer is not None:
        records -= writer.header_lines
    return stored_key, size, records, digest.hexdigest()


def _prune_deltas(db: Session, export_id: int, keep: int) -> None:
    """Drop all but the newest ``keep`` deltas, artifacts included."""
    deltas = _deltas(db, export_id)
    for delta in deltas[: max(len(deltas) - keep, 0)]:
        delete_export_artifact(delta.storage_key)
        db.delete(delta)


def _run_profile(db: Session, db_export: export_models.Export) -> None:
    """A profile export: the profile's indicators, or the attributes behind them.

    An incremental one is a profile *feed*: each delta says which indicators
    joined the profile, changed, or left it (and why), whatever made them
    leave, by diffing the member set with the previous run's full artifact.

    A run of the profile: it sends what the profile released, which leaves
    out the changes its approval gate holds (see profile_gate).
    """
    from app.repositories import detection_profiles, profile_gate, stream_exports

    profile_gate.ready(db_export.profile_id)
    profile = detection_profiles.load(db_export.profile_id)
    index = (
        stream_exports.INDICATORS_INDEX
        if profile["granularity"] == "indicators"
        else stream_exports.ATTRIBUTES_INDEX
    )
    cursor = int(time.time())

    # The previous member set is the previous full artifact: read it before
    # this run overwrites it.
    previous = None
    if db_export.incremental and db_export.cursor is not None and db_export.storage_key:
        previous = _previous_members(db_export.storage_key)

    export = stream_exports.prepare_attribute_export(
        db_export.query or "*",
        db_export.format,
        index=index,
        profile=profile,
        # Just released above: the export sends that release.
        gate_checked=True,
    )
    export.options = db_export.format_options
    stored_key, size, records, checksum = _stream_to_storage(
        None,
        None,
        db_export.format,
        f"export-{db_export.id}.{db_export.format}",
        export=export,
    )
    db_export.storage_key = stored_key
    db_export.file_size = size
    db_export.record_count = records
    db_export.checksum = checksum
    if not db_export.incremental:
        return
    # The first run has nothing to diff against: its full artifact is the base.
    if previous is not None:
        try:
            _write_membership_delta(db, db_export, profile, cursor, previous)
        finally:
            from app.services.redis import get_redis_client

            get_redis_client().delete(*previous)
    db_export.cursor = cursor


def _previous_members(storage_key: str):
    from app.repositories import profile_membership
    from app.services.exports_storage import open_export

    try:
        chunks = open_export(storage_key)
    except Exception:
        # Gone (storage reset): this run is a new base, its consumers resync.
        logger.warning("previous artifact %s unreadable; no delta", storage_key)
        return None
    return profile_membership.load_previous(profile_membership.lines_of(chunks))


def _write_membership_delta(db, db_export, profile, cursor: int, previous) -> None:
    from app.repositories import detection_profiles, profile_gate, profile_membership

    previous_key, details_key = previous
    since = db_export.cursor
    diff = profile_membership.Diff(
        f"export:{db_export.id}",
        profile["rules"],
        detection_profiles.context(cursor),
        previous_key,
        extra={
            "query_string": {"query": db_export.query or "*", "default_field": "value"}
        },
    )
    try:
        released = profile_gate.scope(profile)
        if released is not None:
            exclusions = profile_gate.still_held(profile["rules"])
            ctx = detection_profiles.context(cursor)
            diff.keep_released(
                released["released"],
                profile_gate.held_removed_key(profile["id"]),
                # A removal an exclusion calls for goes out, held or not.
                still_allowed=lambda docs: [
                    d["uuid"]
                    for d in docs
                    if detection_profiles.matches(exclusions, d, ctx)
                ],
            )

        def lines():
            for batch in diff.removals(details_key):
                for record in batch:
                    yield json.dumps(record, default=str) + "\n"
            for batch in diff.added_indicators():
                for doc in batch:
                    yield json.dumps({**doc, "action": "add"}, default=str) + "\n"
            for batch in diff.changed_indicators(since):
                for doc in batch:
                    yield json.dumps({**doc, "action": "update"}, default=str) + "\n"

        _write_delta(db, db_export, cursor, lambda key: _store_lines(key, lines()))
    finally:
        diff.discard()


def _store_lines(key: str, lines) -> tuple:
    """Store an iterable of text lines; ``(stored_key, size, records, sha256)``."""
    digest = hashlib.sha256()
    size = 0
    records = 0
    with tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX_BYTES) as tmp:
        for line in lines:
            data = line.encode("utf-8")
            digest.update(data)
            size += len(data)
            records += 1
            tmp.write(data)
        stored_key = store_export_file(key, tmp)
    return stored_key, size, records, digest.hexdigest()


def _write_delta(db: Session, db_export, cursor: int, stream) -> None:
    previous = _deltas(db, db_export.id)
    seq = previous[-1].seq + 1 if previous else 1
    delta_key, delta_size, delta_records, _ = stream(
        f"export-{db_export.id}-delta-{seq}.{db_export.format}"
    )
    db.add(
        export_models.ExportDelta(
            export_id=db_export.id,
            seq=seq,
            since=db_export.cursor,
            until=cursor,
            storage_key=delta_key,
            record_count=delta_records,
            file_size=delta_size,
            created_at=datetime.now(timezone.utc),
        )
    )
    db.flush()
    keep = RuntimeSettings(db).get_value(
        "exports.delta_retention", default=DEFAULT_DELTA_RETENTION
    )
    _prune_deltas(db, db_export.id, max(int(keep), 1))


def _run_streamed(db: Session, db_export: export_models.Export) -> None:
    """Materialize a streamed-format export, plus its delta when incremental."""
    if db_export.profile_id is not None:
        _run_profile(db, db_export)
        return
    index = INDEX_MAP.get(db_export.index_target, "misp-attributes")
    # Taken before reading: a write landing during the run is in the next delta
    # too, rather than in neither.
    cursor = int(time.time())

    enforce = db_export.index_target in ("attributes", "indicators") and bool(
        RuntimeSettings(db).get_value("warninglists.enforce_on_outputs", default=True)
    )
    stored_key, size, records, checksum = _stream_to_storage(
        index,
        _feed_query(db_export.query, enforce_warninglist=enforce),
        db_export.format,
        f"export-{db_export.id}.{db_export.format}",
        options=db_export.format_options,
    )
    db_export.storage_key = stored_key
    db_export.file_size = size
    db_export.record_count = records
    db_export.checksum = checksum

    if not db_export.incremental:
        return

    # The first run has nothing to diff against: its full artifact is the base.
    if db_export.cursor is not None:
        _write_delta(
            db,
            db_export,
            cursor,
            lambda key: _stream_to_storage(
                index,
                _feed_query(db_export.query, since=db_export.cursor),
                db_export.format,
                key,
            ),
        )

    db_export.cursor = cursor


def _mark_completed(db: Session, db_export: export_models.Export) -> None:
    db_export.status = "completed"
    db_export.finished_at = datetime.now(timezone.utc)
    db_export.last_run_at = db_export.finished_at
    db.commit()
    logger.info(
        "Export %s completed: %s records, %s bytes",
        db_export.id,
        db_export.record_count,
        db_export.file_size,
    )


def run_export(db: Session, export_id: int) -> None:
    """Execute an export job: query OpenSearch, convert, store the artifact.

    Updates the row's status as it progresses. Any failure is recorded on the
    row rather than raised, so the job is observable via the API.
    """
    db_export = db.scalars(
        select(export_models.Export)
        .where(export_models.Export.id == export_id)
        .limit(1)
    ).first()
    if db_export is None:
        logger.error("run_export: export %s not found", export_id)
        return

    db_export.status = "running"
    db_export.started_at = datetime.now(timezone.utc)
    db_export.error = None
    db.commit()

    try:
        if db_export.format in export_schemas.STREAMED_FORMATS:
            _run_streamed(db, db_export)
            _mark_completed(db, db_export)
            return

        index = INDEX_MAP.get(db_export.index_target, "misp-attributes")
        hits = _fetch_hits(index, db_export.query)

        if db_export.format == "misp":
            # MISP format merges all matches into one event via the server-push
            # serializer; record_count reflects the attributes in that event.
            content, extension, _content_type, record_count = _to_misp_json(
                db,
                hits,
                db_export.index_target,
                db_export.name,
                db_export.distribution,
            )
        else:
            content, extension, _content_type = converters.convert(
                db_export.format, hits, db_export.index_target
            )
            record_count = len(hits)

        storage_key = f"export-{db_export.id}.{extension}"
        stored_key = store_export(storage_key, content)

        db_export.storage_key = stored_key
        db_export.file_size = len(content)
        db_export.record_count = record_count
        db_export.checksum = hashlib.sha256(content).hexdigest()
        _mark_completed(db, db_export)
    except Exception as e:
        logger.exception("Export %s failed", export_id)
        db.rollback()
        db_export = db.scalars(
            select(export_models.Export)
            .where(export_models.Export.id == export_id)
            .limit(1)
        ).first()
        if db_export is not None:
            db_export.status = "failed"
            db_export.error = str(e)
            db_export.finished_at = datetime.now(timezone.utc)
            db.commit()


# ── URL tokens ────────────────────────────────────────────────────────────
#
# What a security tool fetches an export with, at /export/{token}: one export
# only, read-only, revocable, optionally expiring and limited to addresses.
# Checked and recorded exactly as an EDL's token is (app.repositories.edls).

EXPORT_TOKEN_PREFIX = "exp_"


def create_token(db: Session, db_export, data: export_schemas.ExportTokenCreate, user):
    """A new token for one export; returns it with its value, shown once."""
    import secrets

    from app.repositories.edls import hash_token

    value = EXPORT_TOKEN_PREFIX + secrets.token_urlsafe(32)
    token = export_models.ExportToken(
        export_id=db_export.id,
        name=data.name,
        prefix=value[: len(EXPORT_TOKEN_PREFIX) + 8],
        token_hash=hash_token(value),
        allowed_ips=data.allowed_ips,
        expires_at=data.expires_at,
        created_by=user.id,
        created_at=datetime.now(timezone.utc),
    )
    db.add(token)
    db.flush()
    return token, value


def tokens_of(db: Session, db_export) -> list:
    return db.scalars(
        select(export_models.ExportToken)
        .where(export_models.ExportToken.export_id == db_export.id)
        .order_by(export_models.ExportToken.created_at.desc())
    ).all()


def get_token(db: Session, db_export, token_id: int):
    token = db.get(export_models.ExportToken, token_id)
    if token is None or token.export_id != db_export.id:
        return None
    return token


def revoke_token(token) -> None:
    if token.revoked_at is None:
        token.revoked_at = datetime.now(timezone.utc)


def find_token(db: Session, value: str):
    """The token row for a presented token, or None."""
    from app.repositories.edls import hash_token

    if not value.startswith(EXPORT_TOKEN_PREFIX) or len(value) > 128:
        return None
    return db.scalars(
        select(export_models.ExportToken)
        .where(export_models.ExportToken.token_hash == hash_token(value))
        .limit(1)
    ).first()


# ── Preview ───────────────────────────────────────────────────────────────
#
# What an export would hold, before it is created or saved: how many records
# its query selects and the beginning of its output, written by the same code
# a run uses. Nothing is stored, and a gated profile's held changes are not
# released (a run releases them first, so its file may differ by those).

PREVIEW_RECORDS = 20
PREVIEW_BYTES = 16 * 1024


def _search_error(error: Exception) -> str:
    """The reason OpenSearch gives for refusing a query, for the form."""
    info = getattr(error, "info", None)
    if isinstance(info, dict):
        detail = info.get("error") or {}
        causes = detail.get("root_cause") or [] if isinstance(detail, dict) else []
        for cause in causes:
            if cause.get("reason"):
                return cause["reason"]
        failed = detail.get("failed_shards") if isinstance(detail, dict) else None
        for shard in failed or []:
            reason = shard.get("reason") or {}
            reason = reason.get("caused_by") or reason
            if isinstance(reason, dict) and reason.get("reason"):
                return reason["reason"]
    return str(getattr(error, "error", None) or error)


def _clip(text: str, records: int, header_lines: int = 0) -> tuple[str, bool]:
    """The first ``records`` lines after a header, within PREVIEW_BYTES."""
    lines = text.splitlines(keepends=True)
    keep = lines[: header_lines + records]
    clipped = "".join(keep)
    truncated = len(keep) < len(lines)
    if len(clipped) > PREVIEW_BYTES:
        clipped = clipped[:PREVIEW_BYTES].rsplit("\n", 1)[0] + "\n"
        truncated = True
    return clipped, truncated


def _preview_streamed(db: Session, preview, client, user_id=None) -> dict:
    from app.repositories import detection_profiles, stream_exports
    from app.services.exports import detection_formats

    if preview.profile_id is not None:
        profile = detection_profiles.load(preview.profile_id)
        index = (
            stream_exports.INDICATORS_INDEX
            if profile["granularity"] == "indicators"
            else stream_exports.ATTRIBUTES_INDEX
        )
        export = stream_exports.prepare_attribute_export(
            preview.query or "*",
            preview.format,
            index=index,
            profile=profile,
            # Not released for a preview: what the profile last released.
            gate_checked=True,
        )
        unit = "indicators"
    else:
        index = INDEX_MAP.get(preview.index_target, "misp-attributes")
        enforce = preview.index_target in ("attributes", "indicators") and bool(
            RuntimeSettings(db).get_value(
                "warninglists.enforce_on_outputs", default=True
            )
        )
        export = stream_exports.PreparedExport(
            index=index,
            format=preview.format,
            query=_feed_query(preview.query, enforce_warninglist=enforce),
            export_timestamp=int(time.time()),
            etag="",
            last_modified=None,
            client=client,
        )
        unit = preview.index_target
    export.options = (
        preview.format_options.model_dump() if preview.format_options else None
    )
    matching = client.count(index=export.index, body={"query": export.query})["count"]

    writer = detection_formats.writer(preview.format)
    header_lines = writer.header_lines if writer is not None else 0
    wanted = header_lines + PREVIEW_RECORDS
    chunks: list[str] = []
    lines = size = 0
    more = False
    # A preview reads a snapshot like a streamed download does, so it takes
    # one of the user's concurrent-export slots and gives way, rather than
    # waiting, when they are all taken or OpenSearch won't open a snapshot.
    limit = RuntimeSettings(db).get_value("exports.max_concurrent_per_user", 3)
    try:
        slot = stream_exports.acquire_slot(user_id, limit)
    except stream_exports.TooManyExports:
        return {
            "matching": matching,
            "unit": unit,
            "error": f"You already have {limit} exports running; "
            "the preview resumes once one finishes",
        }
    try:
        pit_id = stream_exports.open_snapshot(export.client, export.index)
    except stream_exports.SnapshotUnavailable:
        if slot is not None:
            slot.release()
        return {
            "matching": matching,
            "unit": unit,
            "error": "Too many exports in progress; the preview is unavailable "
            "for now",
        }
    # Owns the snapshot and the slot from here, and lets both go when closed.
    output = stream_exports.stream(export, pit_id, slot)
    try:
        for chunk in output:
            chunks.append(chunk)
            lines += chunk.count("\n")
            size += len(chunk)
            if lines > wanted or size > PREVIEW_BYTES:
                # Clipped below, which says the output goes on.
                break
            if lines == wanted:
                # Exactly enough: whether anything follows takes a look.
                more = any(next_chunk for next_chunk in output)
                break
    finally:
        # Closes the snapshot the stream reads from.
        output.close()
    sample, truncated = _clip("".join(chunks), PREVIEW_RECORDS, header_lines)
    return {
        "matching": matching,
        "unit": unit,
        "sample": sample,
        "truncated": truncated or more,
    }


def _preview_records(db: Session, preview, client) -> dict:
    """The formats a run builds in memory (json, csv, misp, stix), from the
    first records: the run's query, without soft-deleted documents."""
    index = INDEX_MAP.get(preview.index_target, "misp-attributes")
    query = {
        "bool": {
            "must": [{"query_string": {"query": preview.query}}],
            "must_not": [{"term": {"deleted": True}}],
        }
    }
    matching = client.count(index=index, body={"query": query})["count"]
    response = client.search(
        index=index, body={"query": query, "size": PREVIEW_RECORDS}
    )
    hits = [h["_source"] for h in response["hits"]["hits"] if h.get("_source")]
    if preview.format == "misp":
        content, *_ = _to_misp_json(
            db,
            hits,
            preview.index_target,
            preview.name or "Export preview",
            preview.distribution if preview.distribution is not None else 0,
        )
    else:
        content, *_ = converters.convert(preview.format, hits, preview.index_target)
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    if preview.format in ("json", "misp", "stix"):
        # Indented to be read: the file itself may be compact.
        try:
            text = json.dumps(json.loads(text), indent=2, default=str) + "\n"
        except ValueError:
            # Not JSON after all: shown as the converter wrote it.
            logger.debug("preview of a %s export is not JSON", preview.format)
    sample, clipped = _clip(text, 10_000)
    return {
        "matching": matching,
        "unit": preview.index_target,
        "sample": sample,
        "sample_records": len(hits),
        "truncated": clipped or matching > len(hits),
        "capped_at": MAX_EXPORT_RECORDS if matching > MAX_EXPORT_RECORDS else None,
    }


def preview_export(
    db: Session, preview: export_schemas.ExportPreview, user_id=None
) -> dict:
    """What an export with these parameters would hold, without creating it.

    An invalid query, a missing profile or a failing conversion comes back
    as ``error``, for the form to show where it is filled in.
    """
    from opensearchpy.exceptions import RequestError, TransportError

    from app.repositories import detection_profiles, stream_exports

    client = get_opensearch_client()
    unit = "indicators" if preview.profile_id is not None else preview.index_target
    try:
        if preview.format in export_schemas.STREAMED_FORMATS:
            return _preview_streamed(db, preview, client, user_id)
        return _preview_records(db, preview, client)
    except (RequestError, TransportError) as e:
        status_code = getattr(e, "status_code", None)
        if isinstance(status_code, int) and status_code >= 500:
            raise
        return {"unit": unit, "error": _search_error(e)}
    except detection_profiles.ProfileNotFound:
        return {"unit": unit, "error": "Detection profile not found"}
    except stream_exports.ExportError as e:
        return {"unit": unit, "error": str(e)}
