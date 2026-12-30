"""Outbound sinks: CRUD, dispatch on publish, and delivery.

Publishing an event enqueues one ``deliver_to_sink`` task per enabled sink on
the dedicated ``sinks`` queue, so a slow or unreachable SIEM never holds up
the workers that ingest and correlate. Each task pages through the event's
attributes, keeps those the sink's filters select, and sends them in batches.
Delivery is at-least-once: a retry after a partial failure resends the
batches that had already gone through.
"""

import fnmatch
import itertools
import logging
from datetime import datetime, timezone
from typing import Iterator, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import sink as sink_models
from app.repositories import stream_exports
from app.schemas import sink as sink_schemas
from app.services.opensearch import get_opensearch_client
from app.services.sinks import formatters
from app.services.sinks.transports import SinkDeliveryError, open_transport

logger = logging.getLogger(__name__)

SINKS_QUEUE = "sinks"
# Attributes per request/frame batch.
BATCH_SIZE = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── CRUD ──────────────────────────────────────────────────────────────────


def get_sinks(db: Session) -> list[sink_models.Sink]:
    return db.scalars(
        select(sink_models.Sink).order_by(sink_models.Sink.name.asc())
    ).all()


def get_sink(db: Session, sink_id: int) -> Optional[sink_models.Sink]:
    return db.scalars(
        select(sink_models.Sink).where(sink_models.Sink.id == sink_id).limit(1)
    ).first()


def _check_profile(db: Session, filters, sink_type: Optional[str] = None) -> None:
    from fastapi import HTTPException, status

    from app.repositories import detection_profiles

    if filters is None:
        return
    if sink_type == "flowintel":
        # A case is an event's: Flowintel takes attributes with their event.
        if filters.sync_membership or filters.indicator_mode:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Flowintel cases are made of events: no membership sync or "
                "indicator mode",
            )
        if filters.profile_id is not None:
            profile = detection_profiles.get_profile(db, filters.profile_id)
            if profile is not None and profile.granularity != "attributes":
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "Flowintel takes a detection profile of attributes",
                )
    profile = None
    if filters.profile_id is not None:
        profile = detection_profiles.get_profile(db, filters.profile_id)
        if profile is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "Detection profile not found"
            )
    if filters.sync_membership and (
        profile is None or profile.granularity != "indicators"
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "membership sync needs a detection profile of indicators",
        )


def create_sink(db: Session, sink: sink_schemas.SinkCreate) -> sink_models.Sink:
    _check_profile(db, sink.filters, sink.type)
    now = _now()
    db_sink = sink_models.Sink(
        name=sink.name,
        type=sink.type,
        enabled=sink.enabled,
        config=sink.config,
        filters=sink.filters.model_dump(),
        created_at=now,
        updated_at=now,
    )
    db.add(db_sink)
    db.commit()
    db.refresh(db_sink)
    return db_sink


# Everything that decides who can read a secret in transit: where it goes,
# and how that connection is authenticated. A stored secret is only reused
# while all of these stay as they were; turning verification off or swapping
# the CA would expose it as surely as a new host.
SECRET_BINDING_FIELDS = (
    "url",
    "host",
    "port",
    "tls",
    "verify_tls",
    "ca_cert",
    # Vendor APIs: where the client secret goes (the token endpoint), where
    # the token goes, and whose credentials they are.
    "login_url",
    "api_url",
    "tenant_id",
    "client_id",
    "scope",
    "workspace_id",
    "username",
)


class SecretRequired(ValueError):
    """The connection settings changed but the secret was not re-entered."""


def _binding(sink_type: str, config: dict) -> dict:
    """The secret-binding settings, with model defaults for omitted ones."""
    fields = sink_schemas.CONFIG_MODELS[sink_type].model_fields
    return {
        name: config.get(name, fields[name].default)
        for name in SECRET_BINDING_FIELDS
        if name in fields
    }


def _merge_secrets(sink_type: str, stored: dict, incoming: dict) -> dict:
    """Keep stored secrets the client sent back masked (or left out).

    Only while the connection settings stay the same: otherwise anyone allowed
    to edit a sink could point it at their own server (or drop TLS
    verification, or swap in their own CA), send the mask back and receive the
    stored token. Changing them needs the secret re-entered.
    """
    merged = dict(incoming)
    unchanged = _binding(sink_type, merged) == _binding(sink_type, stored)
    for field in sink_schemas.SECRET_FIELDS.get(sink_type, ()):
        if merged.get(field) in (None, sink_schemas.SECRET_MASK) and stored.get(field):
            if not unchanged:
                raise SecretRequired(
                    f"the connection settings changed: re-enter {field} to keep using it"
                )
            merged[field] = stored[field]
    return merged


def update_sink(
    db: Session, db_sink: sink_models.Sink, payload: sink_schemas.SinkUpdate
) -> sink_models.Sink:
    if payload.name is not None:
        db_sink.name = payload.name
    if payload.enabled is not None:
        db_sink.enabled = payload.enabled
    if payload.config is not None:
        db_sink.config = sink_schemas.validate_config(
            db_sink.type,
            _merge_secrets(db_sink.type, db_sink.config or {}, payload.config),
        )
    if payload.filters is not None:
        _check_profile(db, payload.filters, db_sink.type)
        db_sink.filters = payload.filters.model_dump()
    db_sink.updated_at = _now()
    db.commit()
    db.refresh(db_sink)
    return db_sink


def delete_sink(db: Session, db_sink: sink_models.Sink) -> None:
    sink_id = db_sink.id
    db.delete(db_sink)
    db.commit()
    forget_membership(sink_id)


# ── Dispatch ──────────────────────────────────────────────────────────────


def dispatch_published_event(db: Session, event_uuid: str) -> int:
    """Queue a delivery of ``event_uuid`` to every enabled sink."""
    from app.worker import tasks

    # Membership-synced sinks get the profile's changes on their own
    # schedule, not event by event.
    sink_ids = [
        sink.id
        for sink in db.scalars(
            select(sink_models.Sink).where(sink_models.Sink.enabled.is_(True))
        ).all()
        if not (sink.filters or {}).get("sync_membership")
    ]
    for sink_id in sink_ids:
        tasks.deliver_to_sink.apply_async((sink_id, event_uuid), queue=SINKS_QUEUE)
    return len(sink_ids)


# ── Delivery ──────────────────────────────────────────────────────────────


def _matches(patterns: list[str], tags: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(tag, p) for p in patterns for tag in tags)


def _consolidate(records: list[dict], seen: set) -> list[dict]:
    """One record per type + value, carrying its consolidated indicator.

    Context types (text, comments) are left out. ``seen`` spans the whole delivery, so a value in several batches is sent
    once. A value whose indicator isn't built yet (the sync runs every few
    seconds) goes out as its attribute's record.
    """
    from app.repositories import indicators as indicators_repository

    keyed = []
    for record in records:
        # Context (comments, text) is not an indicator.
        if record["type"] in indicators_repository.NON_INDICATOR_TYPES:
            continue
        key = indicators_repository.indicator_uuid(record["type"], record["value"])
        if key not in seen:
            seen.add(key)
            keyed.append((key, record))
    found = indicators_repository.get_indicators(key for key, _ in keyed)
    return [
        formatters.with_indicator(record, found[key]) if key in found else record
        for key, record in keyed
    ]


def _above_min_score(records: list[dict], min_score: int) -> list[dict]:
    """Records whose indicator scores at least ``min_score``.

    A record without an indicator yet (its attribute was written in the last
    few seconds) is fresh, so it is kept.
    """
    from app.repositories import indicators as indicators_repository

    keys = [
        indicators_repository.indicator_uuid(r["type"], r["value"]) for r in records
    ]
    found = indicators_repository.get_indicators(keys)
    return [
        record
        for key, record in zip(keys, records)
        if (found.get(key) or {}).get("score") is None
        or found[key]["score"] >= min_score
    ]


def _in_profile(rules, attributes: list[dict], event: Optional[dict]) -> list[dict]:
    """The attributes whose indicator (or, new, the attribute) a profile selects."""
    from app.repositories import detection_profiles

    if not attributes:
        return []
    found = detection_profiles.indicators_for(attributes)
    ctx = detection_profiles.context()
    return [
        a
        for a in attributes
        if detection_profiles.attribute_matches(rules, a, found, ctx, event)
    ]


def select_records(
    attributes: list[dict], event: dict, filters: dict, seen: Optional[set] = None
) -> list[dict]:
    """The records a sink's tag filters keep (type/to_ids are done in the query)."""
    include = filters.get("tags") or []
    exclude = filters.get("exclude_tags") or []
    profile = filters.get("profile")
    if profile is not None:
        attributes = _in_profile(profile, attributes, event)
    built = [formatters.build_record(attribute, event) for attribute in attributes]
    if filters.get("indicator_mode"):
        built = _consolidate(built, seen if seen is not None else set())
    if filters.get("min_score"):
        built = _above_min_score(built, int(filters["min_score"]))
    records = []
    for record in built:
        tags = formatters.filter_tags(record)
        if include and not _matches(include, tags):
            continue
        if exclude and _matches(exclude, tags):
            continue
        records.append(record)
    return records


def _attribute_query(event_uuid: str, filters: dict) -> dict:
    query: list = [{"term": {"event_uuid": event_uuid}}]
    if filters.get("to_ids_only", True):
        query.append({"term": {"to_ids": True}})
    if filters.get("types"):
        query.append({"terms": {"type.keyword": filters["types"]}})
    must_not: list = [{"term": {"deleted": True}}]
    if filters.get("exclude_warninglisted", True):
        from app.repositories.warninglists import WARNINGLISTED

        must_not.append(WARNINGLISTED)
    return {"bool": {"filter": query, "must_not": must_not}}


def _iter_attribute_batches(event_uuid: str, filters: dict) -> Iterator[list[dict]]:
    client = get_opensearch_client()
    for hits in stream_exports.iter_pit_pages(
        client, "misp-attributes", _attribute_query(event_uuid, filters)
    ):
        yield [hit["_source"] for hit in hits]


def _get_event(event_uuid: str) -> Optional[dict]:
    response = get_opensearch_client().get(
        index="misp-events", id=event_uuid, ignore=[404]
    )
    return response.get("_source") if response.get("found") else None


def effective_filters(sink: sink_models.Sink, apply_filters: bool = True) -> dict:
    """The filters a delivery applies.

    ``apply_filters=False`` (sends from notebooks and reactor scripts) skips
    the sink's *selection*: IDS-only, types, include tags. Its *exclusions*
    (``exclude_tags``, e.g. ``tlp:red``, and warninglisted values) always
    apply: code can choose what to send, not override what must never leave.
    """
    filters = dict(sink.filters or {})
    if filters.get("profile_id") is not None:
        return _profile_filters(filters, apply_filters)
    if apply_filters:
        return filters
    return {
        "to_ids_only": False,
        "types": [],
        "tags": [],
        "exclude_tags": filters.get("exclude_tags") or [],
        "exclude_warninglisted": filters.get("exclude_warninglisted", True),
        # The shape of what is sent, not a selection.
        "indicator_mode": filters.get("indicator_mode", False),
    }


def _profile_filters(filters: dict, apply_filters: bool) -> dict:
    """A profile in place of the sink's selection filters.

    The query keeps its cheap prefilters (types, to_ids, warninglists); the
    profile itself is checked per attribute. The sink's own exclusions
    (``exclude_tags``, by default tlp:red, and warninglisted values) still
    hold on top of the profile: they are what must never leave this sink,
    whatever the profile allows. Sends from code (``apply_filters=False``)
    keep the profile's exclusions only.
    """
    from app.repositories import detection_profiles

    try:
        profile = detection_profiles.load(filters["profile_id"])
    except detection_profiles.ProfileNotFound:
        # Deleting a profile in use is refused; this is a race, not a default.
        raise SinkDeliveryError("the sink's detection profile no longer exists")
    rules = (
        profile["rules"]
        if apply_filters
        else detection_profiles.exclusions_only(profile["rules"])
    )
    return {
        "profile": rules,
        "to_ids_only": rules.to_ids,
        "types": rules.types,
        "tags": [],
        "exclude_tags": filters.get("exclude_tags") or [],
        "exclude_warninglisted": rules.exclude_warninglisted
        or filters.get("exclude_warninglisted", True),
        "indicator_mode": profile["granularity"] == "indicators",
        "min_score": 0,
    }


def _send_in_batches(sink: sink_models.Sink, batches: Iterator[list[dict]]) -> int:
    """Send records over one transport, BATCH_SIZE at a time."""
    transport = open_transport(sink.type, sink.config, sink.id)
    sent = 0
    try:
        pending: list[dict] = []
        for records in batches:
            # Filters have judged them: the indicators' local tags stay here.
            pending.extend(
                {k: v for k, v in r.items() if k != "local_tags"} for r in records
            )
            while len(pending) >= BATCH_SIZE:
                transport.send(pending[:BATCH_SIZE])
                sent += BATCH_SIZE
                pending = pending[BATCH_SIZE:]
        if pending:
            transport.send(pending)
            sent += len(pending)
    finally:
        transport.close()
    return sent


def deliver_event(
    sink: sink_models.Sink, event_uuid: str, apply_filters: bool = True
) -> int:
    """Send the attributes of ``event_uuid`` that ``sink`` selects.

    Returns how many were sent; raises SinkDeliveryError when the sink
    can't be reached or rejects a batch.
    """
    event = _get_event(event_uuid)
    if event is None or event.get("deleted"):
        logger.info("sink %s: event %s is gone, nothing to send", sink.id, event_uuid)
        return 0

    filters = effective_filters(sink, apply_filters)
    # Event tags apply to every attribute, so an excluded event is skipped
    # without reading any.
    event_tags = formatters.tag_names(event.get("tags"))
    if filters.get("exclude_tags") and _matches(filters["exclude_tags"], event_tags):
        return 0

    seen: set = set()
    return _send_in_batches(
        sink,
        (
            select_records(attributes, event, filters, seen)
            for attributes in _iter_attribute_batches(event_uuid, filters)
        ),
    )


def _uuids_query(uuids: list[str], filters: dict) -> dict:
    """Live attributes among ``uuids`` that pass the query-side filters."""
    query = _attribute_query("", filters)
    query["bool"]["filter"][0] = {"terms": {"uuid.keyword": uuids}}
    return query


def deliver_attributes(
    sink: sink_models.Sink, attribute_uuids: list[str], apply_filters: bool = True
) -> int:
    """Send the given attributes, with their events' context."""
    filters = effective_filters(sink, apply_filters)

    seen: set = set()

    def batches():
        client = get_opensearch_client()
        for hits in stream_exports.iter_pit_pages(
            client, "misp-attributes", _uuids_query(attribute_uuids, filters)
        ):
            attributes = [hit["_source"] for hit in hits]
            event_ids = {a["event_uuid"] for a in attributes if a.get("event_uuid")}
            events = {}
            if event_ids:
                response = client.mget(
                    index="misp-events", body={"ids": list(event_ids)}
                )
                events = {
                    d["_id"]: d["_source"] for d in response["docs"] if d.get("found")
                }
            for event_uuid, group in _group_by_event(attributes).items():
                yield select_records(group, events.get(event_uuid, {}), filters, seen)

    return _send_in_batches(sink, batches())


def _group_by_event(attributes: list[dict]) -> dict:
    groups: dict = {}
    for attribute in attributes:
        groups.setdefault(attribute.get("event_uuid"), []).append(attribute)
    return groups


def deliver_records(
    sink: sink_models.Sink, records: list[dict], apply_filters: bool = True
) -> int:
    """Send caller-built records (validated by the send service).

    Records have no attribute behind them, so ``to_ids_only`` doesn't apply;
    types and tag filters, and tag exclusions, do.
    """
    filters = effective_filters(sink, apply_filters)
    include = filters.get("tags") or []
    exclude = filters.get("exclude_tags") or []
    types = set(filters.get("types") or [])
    if filters.get("profile") is not None:
        records = _records_in_profile(filters["profile"], records)
    selected = []
    for record in records:
        tags = formatters.filter_tags(record)
        if types and record["type"] not in types:
            continue
        if include and not _matches(include, tags):
            continue
        if exclude and _matches(exclude, tags):
            continue
        selected.append(record)
    return _send_in_batches(sink, iter([selected]))


def _records_in_profile(rules, records: list[dict]) -> list[dict]:
    """Caller-built records a profile selects, judged as attributes."""
    from app.repositories import detection_profiles

    if not records:
        return []
    found = detection_profiles.indicators_for(records)
    ctx = detection_profiles.context()
    return [
        r
        for r in records
        if detection_profiles.attribute_matches(
            rules, r, found, ctx, {"tags": (r.get("event") or {}).get("tags") or []}
        )
    ]


MEMBERSHIP_LOCK_SECONDS = 30 * 60


def membership_sinks(db: Session) -> list[int]:
    """Enabled sinks that keep in step with a profile's members."""
    return [
        sink.id
        for sink in db.scalars(
            select(sink_models.Sink).where(sink_models.Sink.enabled.is_(True))
        ).all()
        if (sink.filters or {}).get("sync_membership")
        and (sink.filters or {}).get("profile_id") is not None
    ]


def deliver_membership(sink: sink_models.Sink) -> int:
    """Send the sink what changed in its profile's members since last time.

    Adds (``action: add``) and removals (``action: remove``, with the rule
    the indicator now fails). The first sync sends every member. The new
    member set is kept only once everything is delivered, so a failed sync
    is retried with the same changes. The sink's own exclusions narrow the
    members like the profile's rules do.
    """
    from app.repositories import detection_profiles, profile_gate, profile_membership
    from app.services.redis import get_redis_client

    filters = sink.filters or {}
    try:
        profile = detection_profiles.load(filters["profile_id"])
    except detection_profiles.ProfileNotFound:
        raise SinkDeliveryError("the sink's detection profile no longer exists")
    # A run of the profile: release its changes, less what its approval
    # gate holds; only released members are sent.
    profile_gate.ready(profile["id"])
    rules = profile["rules"]
    rules = rules.model_copy(
        update={
            "exclude_tags": list(rules.exclude_tags)
            + list(filters.get("exclude_tags") or []),
            "exclude_warninglisted": rules.exclude_warninglisted
            or filters.get("exclude_warninglisted", True),
        }
    )

    redis = get_redis_client()
    owner = f"sink:{sink.id}"
    state = profile_membership.state_key(owner)
    lock = f"{state}:lock"
    if not redis.set(lock, "1", nx=True, ex=MEMBERSHIP_LOCK_SECONDS):
        return 0
    try:
        ctx = detection_profiles.context()
        diff = profile_membership.Diff(owner, rules, ctx, state)
        try:
            # Only what the profile released: whatever joined since the
            # check above waits for the next sync, and a removal it holds
            # isn't sent, unless the sink's own exclusions call for it.
            if profile_gate.scope(profile) is not None:
                exclusions = profile_gate.still_held(rules)
                diff.keep_released(
                    profile_gate.baseline_key(profile["id"]),
                    profile_gate.held_removed_key(profile["id"]),
                    still_allowed=lambda docs: [
                        d["uuid"]
                        for d in docs
                        if detection_profiles.matches(exclusions, d, ctx)
                    ],
                )
            batches = itertools.chain(
                (
                    [formatters.removal_record(r) for r in batch]
                    for batch in diff.removals()
                ),
                (
                    [
                        formatters.indicator_record(doc)
                        for doc in exclusions_hold(rules, batch, diff)
                    ]
                    for batch in diff.added_indicators()
                ),
            )
            sent = _send_in_batches(sink, batches)
        except Exception:
            diff.discard()
            raise
        diff.commit(state)
        return sent
    finally:
        redis.delete(lock)


def exclusions_hold(rules, docs: list[dict], diff) -> list[dict]:
    """The indicators whose attributes, as they are now, pass the exclusions.

    An indicator can be a sync behind its attributes: one tagged tlp:red a
    second ago mustn't leave as an add on its stale indicator. Those that
    fail are withheld from this run (and from the set kept as delivered), so
    the next sync looks at them again.
    """
    from app.repositories import detection_profiles
    from app.repositories import indicators as indicators_repository

    if not docs:
        return []
    client = get_opensearch_client()
    exclusions = detection_profiles.exclusions_only(rules)
    ctx = detection_profiles.context()
    keys = {(d.get("type"), d.get("value")): d for d in docs}
    attributes: dict = {}
    for clause in indicators_repository.value_clauses({v for _, v in keys}):
        query = {"bool": {"filter": [clause, {"term": {"deleted": False}}]}}
        for hits in stream_exports.iter_pit_pages(client, "misp-attributes", query):
            for hit in hits:
                source = hit["_source"]
                key = (source.get("type"), source.get("value"))
                if key in keys:
                    attributes.setdefault(key, []).append(source)
    event_ids = {
        a["event_uuid"]
        for group in attributes.values()
        for a in group
        if a.get("event_uuid")
    }
    events = {}
    if event_ids:
        response = client.mget(index="misp-events", body={"ids": list(event_ids)})
        events = {d["_id"]: d["_source"] for d in response["docs"] if d.get("found")}

    kept, withheld = [], []
    for key, doc in keys.items():
        if all(
            detection_profiles.matches(
                exclusions,
                detection_profiles.attribute_indicator(
                    a, events.get(a.get("event_uuid")), ctx
                ),
                ctx,
            )
            for a in attributes.get(key, [])
        ):
            kept.append(doc)
        else:
            withheld.append(doc["uuid"])
    diff.withhold(withheld)
    return kept


def forget_membership(sink_id: int) -> None:
    """Drop a sink's last member set: its next sync sends every member."""
    from app.repositories import profile_membership
    from app.services.redis import get_redis_client

    get_redis_client().delete(profile_membership.state_key(f"sink:{sink_id}"))


def record_success(db: Session, sink_id: int, delivered: int) -> None:
    now = _now()
    db.execute(
        update(sink_models.Sink)
        .where(sink_models.Sink.id == sink_id)
        .values(
            {
                sink_models.Sink.last_attempt_at: now,
                sink_models.Sink.last_success_at: now,
                sink_models.Sink.delivered_count: sink_models.Sink.delivered_count
                + delivered,
            }
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()


def record_failure(db: Session, sink_id: int, error: str, final: bool) -> None:
    """Keep the error visible; count the delivery as failed once retries end."""
    now = _now()
    values = {
        sink_models.Sink.last_attempt_at: now,
        sink_models.Sink.last_error: error[:2000],
        sink_models.Sink.last_error_at: now,
    }
    if final:
        values[sink_models.Sink.failed_count] = sink_models.Sink.failed_count + 1
    db.execute(
        update(sink_models.Sink)
        .where(sink_models.Sink.id == sink_id)
        .values(values)
        .execution_options(synchronize_session=False)
    )
    db.commit()


# ── Test ──────────────────────────────────────────────────────────────────

TEST_RECORD_ATTRIBUTE = {
    "uuid": "00000000-0000-4000-8000-000000000000",
    "type": "ip-dst",
    "category": "Network activity",
    "value": "192.0.2.1",
    "to_ids": True,
    "comment": "misp-workbench sink test message",
    "tags": [{"name": "misp-workbench:test"}],
}
TEST_RECORD_EVENT = {
    "uuid": "00000000-0000-4000-8000-000000000001",
    "info": "misp-workbench sink test",
    "threat_level": 4,
    "tags": [],
}


def send_test(sink: sink_models.Sink) -> sink_schemas.SinkTestResult:
    """Send one synthetic indicator (192.0.2.1, TEST-NET-1) to the sink.

    Vendor APIs are checked instead (credentials and permissions): an
    indicator sent there could block, and would stay until it expired.
    """
    record = formatters.build_record(TEST_RECORD_ATTRIBUTE, TEST_RECORD_EVENT)
    transport = open_transport(sink.type, sink.config, sink.id)
    try:
        if hasattr(transport, "check"):
            transport.check()
        else:
            transport.send([record])
    except SinkDeliveryError as error:
        return sink_schemas.SinkTestResult(ok=False, error=str(error))
    finally:
        transport.close()
    return sink_schemas.SinkTestResult(ok=True)
