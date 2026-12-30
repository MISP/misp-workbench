import logging
import math
import time
from datetime import datetime
from uuid import UUID, uuid4
from typing import Optional
from app.worker import tasks
from app.services.opensearch import get_opensearch_client
from app.services.vulnerability_lookup import lookup as vulnerability_lookup
from app.services.rulezet import lookup as rulezet_lookup
from app.models import feed as feed_models
from app.models import tag as tag_models
from app.models import organisation as org_models
from app.repositories import tags as tags_repository
from app.repositories import attributes as attributes_repository
from app.repositories import correlations as correlations_repository
from app.repositories import indicators as indicators_repository
from app.schemas import event as event_schemas
from app.schemas import user as user_schemas
from app.schemas import organisations as org_schemas
import app.schemas.attribute as attribute_schemas
import app.schemas.vulnerability as vulnerability_schemas
from fastapi import HTTPException, status, Query
from fastapi_pagination import Page, Params
from opensearchpy.exceptions import NotFoundError
from pymisp import MISPEvent, MISPOrganisation
from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def get_events_from_opensearch(
    params: Params,
    info: str = None,
    deleted: bool = None,
    uuid: str = None,
) -> Page[event_schemas.Event]:
    client = get_opensearch_client()

    must_clauses = []
    if info is not None:
        must_clauses.append({"match": {"info": info}})
    if deleted is not None:
        must_clauses.append({"term": {"deleted": deleted}})
    if uuid is not None:
        must_clauses.append({"term": {"uuid.keyword": uuid}})

    query_body = {
        "query": {"bool": {"must": must_clauses}},
        "from": (params.page - 1) * params.size,
        "size": params.size,
        "sort": [{"timestamp": {"order": "desc"}}],
    }

    response = client.search(index="misp-events", body=query_body)
    total = response["hits"]["total"]["value"]
    hits = response["hits"]["hits"]

    items = []
    for hit in hits:
        source = hit["_source"]
        source.setdefault("attributes", [])
        source.setdefault("objects", [])
        items.append(event_schemas.Event.model_validate(source))

    pages = math.ceil(total / params.size) if params.size > 0 else 0
    return Page(items=items, total=total, page=params.page, size=params.size, pages=pages)


def get_event_from_opensearch(
    event_uuid: UUID, full: bool = False
) -> Optional[event_schemas.Event]:
    client = get_opensearch_client()

    try:
        doc = client.get(index="misp-events", id=str(event_uuid))
        source = doc["_source"]
    except NotFoundError:
        return None

    if full:
        uuid_str = str(event_uuid)

        # Fetch standalone attributes (no parent object)
        attr_resp = client.search(
            index="misp-attributes",
            body={
                "query": {
                    "bool": {
                        "must": [{"term": {"event_uuid": uuid_str}}],
                        "must_not": [{"exists": {"field": "object_uuid"}}],
                    }
                },
                "size": 10000,
            },
        )
        source["attributes"] = [
            h["_source"] for h in attr_resp["hits"]["hits"]
        ]

        # Fetch objects
        obj_resp = client.search(
            index="misp-objects",
            body={
                "query": {"term": {"event_uuid": uuid_str}},
                "size": 10000,
            },
        )
        obj_hits = obj_resp["hits"]["hits"]

        if obj_hits:
            # Batch-fetch attributes belonging to these objects
            object_uuids = [str(h["_source"]["uuid"]) for h in obj_hits]
            obj_attr_resp = client.search(
                index="misp-attributes",
                body={
                    "query": {"terms": {"object_uuid": object_uuids}},
                    "size": 10000,
                },
            )
            attrs_by_obj = {}
            for h in obj_attr_resp["hits"]["hits"]:
                src = h["_source"]
                key = src.get("object_uuid")
                if key:
                    attrs_by_obj.setdefault(key, []).append(src)

            # Object references live in their own index, keyed by the object
            # they point *from*. Without this join every object comes back
            # unrelated to every other, which is exactly the structure the
            # event graph exists to show.
            refs_resp = client.search(
                index="misp-object-references",
                # No index is provisioned up front - each is created by its
                # first write. An instance that has never recorded an object
                # reference therefore has no such index, which is a legitimate
                # empty result here, not a failure.
                ignore_unavailable=True,
                body={
                    "query": {
                        "bool": {
                            # `.keyword`: the reference index maps its uuid
                            # fields as analyzed text, which a full uuid never
                            # matches term-wise (unlike misp-objects, which
                            # maps event_uuid as a keyword outright).
                            "must": [{"terms": {"source_uuid.keyword": object_uuids}}],
                            "must_not": [{"term": {"deleted": True}}],
                        }
                    },
                    "size": 10000,
                },
            )
            refs_by_obj = {}
            for h in refs_resp["hits"]["hits"]:
                src = h["_source"]
                key = src.get("source_uuid")
                if key:
                    refs_by_obj.setdefault(key, []).append(src)

            for hit in obj_hits:
                obj_src = hit["_source"]
                obj_uuid = str(obj_src.get("uuid", ""))
                obj_src["attributes"] = attrs_by_obj.get(obj_uuid, [])
                obj_src["object_references"] = refs_by_obj.get(obj_uuid, [])

            source["objects"] = [h["_source"] for h in obj_hits]
        else:
            source["objects"] = []
    else:
        source.setdefault("attributes", [])
        source.setdefault("objects", [])

    return event_schemas.Event.model_validate(source)


# The most events an attribute match brings into an event search. A broad
# query ("type:ip-dst") can match millions of attributes; the events behind
# the first ones (by number of matching attributes) are enough to look at,
# and the response says when the list was cut.
ATTRIBUTE_MATCH_EVENT_CAP = 10_000

# How many matching values an event result shows as the reason it matched.
ATTRIBUTE_MATCH_SAMPLE_VALUES = 3


def _match_everything(query: Optional[str]) -> bool:
    return not query or query.strip() in ("", "*")


def _events_matching_attributes(
    client, query: str, include_deleted: bool
) -> tuple[dict, bool]:
    """
    The events holding an attribute that matches the query, as
    {event_uuid: number of matching attributes}, and whether the cap cut the
    list. The attributes are searched as the attributes tab searches them.
    """
    bool_query = {
        "must": {"query_string": {"query": query, "default_field": "value"}},
    }
    if not include_deleted:
        bool_query["filter"] = {"term": {"deleted": False}}

    response = client.search(
        index="misp-attributes",
        body={
            "size": 0,
            "query": {"bool": bool_query},
            "aggs": {
                "events": {
                    "terms": {
                        "field": "event_uuid",
                        "size": ATTRIBUTE_MATCH_EVENT_CAP,
                        "order": {"_count": "desc"},
                    }
                }
            },
        },
    )
    agg = response["aggregations"]["events"]
    counts = {bucket["key"]: bucket["doc_count"] for bucket in agg["buckets"]}
    return counts, agg.get("sum_other_doc_count", 0) > 0


def _events_query(
    client,
    query: Optional[str],
    include_deleted: bool,
    match_attributes: bool,
) -> tuple[dict, Optional[dict], dict]:
    """
    The events query: events whose own fields match, or, with
    match_attributes, events that hold a matching attribute. Returns it, the
    attribute match counts per event (None when attributes weren't searched)
    and what the response says about the attribute match.

    Events with more matching attributes score higher, in coarse steps: one
    clause per power of two keeps the query small however many events there
    are.
    """
    query = query or "*"
    event_fields = {
        "query_string": {
            "query": query,
            "default_field": "info",
            "_name": "event_fields",
        }
    }
    info = {
        "enabled": False,
        "events": 0,
        "capped": False,
        "cap": ATTRIBUTE_MATCH_EVENT_CAP,
    }

    counts = None
    if match_attributes and not _match_everything(query):
        counts, capped = _events_matching_attributes(client, query, include_deleted)
        info.update(enabled=True, events=len(counts), capped=capped)

    if counts:
        steps: dict[int, list] = {}
        for event_uuid, count in counts.items():
            steps.setdefault(int(math.log2(count)), []).append(event_uuid)
        bool_query = {
            "should": [event_fields]
            + [
                {
                    "constant_score": {
                        "filter": {"terms": {"uuid.keyword": uuids}},
                        "boost": 1 + step,
                        "_name": "attributes",
                    }
                }
                for step, uuids in sorted(steps.items())
            ],
            "minimum_should_match": 1,
        }
    else:
        bool_query = {"must": event_fields}

    if not include_deleted:
        bool_query["filter"] = {"term": {"deleted": False}}
    return {"bool": bool_query}, counts, info


def _sample_matching_values(
    client, query: str, include_deleted: bool, event_uuids: list
) -> dict:
    """A few of the matching attributes of each event on the page."""
    if not event_uuids:
        return {}
    filters = [{"terms": {"event_uuid": event_uuids}}]
    if not include_deleted:
        filters.append({"term": {"deleted": False}})
    response = client.search(
        index="misp-attributes",
        body={
            "size": 0,
            "query": {
                "bool": {
                    "must": {
                        "query_string": {"query": query, "default_field": "value"}
                    },
                    "filter": filters,
                }
            },
            "aggs": {
                "events": {
                    "terms": {"field": "event_uuid", "size": len(event_uuids)},
                    "aggs": {
                        "sample": {
                            "top_hits": {
                                "size": ATTRIBUTE_MATCH_SAMPLE_VALUES,
                                "_source": ["value", "type"],
                                "sort": [{"@timestamp": {"order": "desc"}}],
                            }
                        }
                    },
                }
            },
        },
    )
    return {
        bucket["key"]: [
            {"value": hit["_source"].get("value"), "type": hit["_source"].get("type")}
            for hit in bucket["sample"]["hits"]["hits"]
        ]
        for bucket in response["aggregations"]["events"]["buckets"]
    }


def search_events(
    query: str = None,
    page: int = 0,
    from_value: int = 0,
    size: int = 10,
    sort_by: str = "@timestamp",
    sort_order: str = "desc",
    include_deleted: bool = False,
    match_attributes: bool = True,
):
    """
    Search events. With match_attributes (the default) an event also matches
    when it holds an attribute that matches the query, so searching a value
    finds the events it is in; each result then says why it matched.
    """
    OpenSearchClient = get_opensearch_client()

    events_query, counts, attribute_match = _events_query(
        OpenSearchClient, query, include_deleted, match_attributes
    )
    search_body = {
        "query": events_query,
        "from": from_value,
        "size": size,
        "sort": [{sort_by: {"order": sort_order}}],
        # The exact total, not "10000+": Explore shows it.
        "track_total_hits": True,
    }
    response = OpenSearchClient.search(index="misp-events", body=search_body)
    hits = response["hits"]["hits"]

    if counts is not None:
        page_uuids = [
            hit["_source"]["uuid"]
            for hit in hits
            if hit["_source"].get("uuid") in counts
        ]
        samples = _sample_matching_values(
            OpenSearchClient, query, include_deleted, page_uuids
        )
        for hit in hits:
            event_uuid = hit["_source"].get("uuid")
            hit["match"] = {
                "event_fields": "event_fields" in hit.get("matched_queries", []),
                "attribute_count": counts.get(event_uuid, 0),
                "attribute_values": samples.get(event_uuid, []),
            }

    return {
        "page": page,
        "size": size,
        "total": response["hits"]["total"]["value"],
        "took": response["took"],
        "timed_out": response["timed_out"],
        "max_score": response["hits"]["max_score"],
        "attribute_match": attribute_match,
        "results": hits,
    }


def search_events_histogram(
    query: str = None,
    interval: str = "1d",
    include_deleted: bool = False,
    match_attributes: bool = True,
):
    """Events over time, matched as search_events matches them."""
    OpenSearchClient = get_opensearch_client()

    events_query, _, _ = _events_query(
        OpenSearchClient, query, include_deleted, match_attributes
    )
    search_body = {
        "size": 0,
        "query": events_query,
        "aggs": {
            "events_over_time": {
                "date_histogram": {
                    "field": "@timestamp",
                    "calendar_interval": interval,
                    "min_doc_count": 0,
                }
            }
        },
    }

    response = OpenSearchClient.search(index="misp-events", body=search_body)
    return {"buckets": response["aggregations"]["events_over_time"]["buckets"]}


def get_event_by_info(info: str) -> Optional[event_schemas.Event]:
    client = get_opensearch_client()
    response = client.search(
        index="misp-events",
        # A deleted event stays in the index as a tombstone; it doesn't
        # hold on to its info.
        body={
            "query": {
                "bool": {
                    "filter": [{"term": {"info.keyword": info}}],
                    "must_not": [{"term": {"deleted": True}}],
                }
            },
            "size": 1,
        },
    )
    hits = response["hits"]["hits"]
    if not hits:
        return None
    source = hits[0]["_source"]
    source.setdefault("attributes", [])
    source.setdefault("objects", [])
    return event_schemas.Event.model_validate(source)


def get_event_by_uuid(db, event_uuid, full: bool = False) -> Optional[event_schemas.Event]:
    """Alias for get_event_from_opensearch used by feeds/servers/mcp."""
    return get_event_from_opensearch(UUID(str(event_uuid)), full=full)


def get_events_by_uuids(db, uuids) -> list[event_schemas.Event]:
    """Alias for get_events_by_uuids_from_opensearch used by feeds."""
    return get_events_by_uuids_from_opensearch(uuids)


def get_event_uuids_from_opensearch() -> list[str]:
    """Return all event UUIDs from OpenSearch (used for server push)."""
    client = get_opensearch_client()
    uuids = []
    search_after = None
    while True:
        body = {
            "query": {"match_all": {}},
            "_source": ["uuid"],
            "size": 500,
            "sort": [{"uuid.keyword": "asc"}],
        }
        if search_after:
            body["search_after"] = search_after
        response = client.search(index="misp-events", body=body)
        hits = response["hits"]["hits"]
        if not hits:
            break
        uuids.extend(hit["_source"]["uuid"] for hit in hits)
        if len(hits) < 500:
            break
        search_after = hits[-1]["sort"]
    return uuids


def count_events_for_retention(period_days: int, exempt_tags: list[str]) -> dict:
    client = get_opensearch_client()
    cutoff = int(time.time()) - period_days * 86400
    must_not = (
        [{"match_phrase": {"tags.name": tag}} for tag in exempt_tags]
        if exempt_tags
        else []
    )
    body = {
        "query": {
            "bool": {
                "must": [
                    {"range": {"timestamp": {"lt": cutoff}}},
                    {"term": {"deleted": False}},
                ],
                "must_not": must_not,
            }
        }
    }
    response = client.count(index="misp-events", body=body)
    return {"count": response["count"], "period_days": period_days}


def get_events_by_uuids_from_opensearch(uuids) -> list[event_schemas.Event]:
    """Return events matching the given UUIDs from OpenSearch."""
    client = get_opensearch_client()
    uuids = [str(u) for u in uuids]
    if not uuids:
        return []
    response = client.search(
        index="misp-events",
        body={"query": {"terms": {"uuid.keyword": uuids}}, "size": len(uuids)},
    )
    events = []
    for hit in response["hits"]["hits"]:
        source = hit["_source"]
        source.setdefault("attributes", [])
        source.setdefault("objects", [])
        events.append(event_schemas.Event.model_validate(source))
    return events


def event_source(kind: str, id: Optional[int] = None, name: Optional[str] = None) -> dict:
    """Where an event came from: ``local``, a ``feed`` or a MISP ``server``.

    Consolidated indicators count their sources from it.
    """
    return {"type": kind, "id": id, "name": name}


def create_event(
    db: Session, event: event_schemas.EventCreate, source: Optional[dict] = None
) -> event_schemas.Event:
    client = get_opensearch_client()
    event_uuid = str(event.uuid or uuid4())
    now = int(time.time())
    ts = event.timestamp or now

    org = db.scalars(
        select(org_models.Organisation).filter_by(id=event.org_id).limit(1)
    ).first()
    org_dict = org_schemas.Organisation.model_validate(org).model_dump(mode="json") if org else None

    event_doc = {
        "uuid": event_uuid,
        "org_id": event.org_id,
        "date": (event.date or datetime.now()).strftime("%Y-%m-%d") if event.date else datetime.now().strftime("%Y-%m-%d"),
        "info": event.info,
        "user_id": event.user_id,
        "published": event.published or False,
        "analysis": event.analysis.value if hasattr(event.analysis, "value") else (event.analysis or 0),
        "attribute_count": 0,
        "object_count": 0,
        "orgc_id": event.orgc_id or event.org_id,
        "timestamp": ts,
        "distribution": event.distribution.value if hasattr(event.distribution, "value") else (event.distribution or 0),
        "sharing_group_id": event.sharing_group_id,
        "sharing_group": None,
        "proposal_email_lock": event.proposal_email_lock or False,
        "locked": event.locked or False,
        "threat_level": event.threat_level.value if hasattr(event.threat_level, "value") else (event.threat_level or 4),
        "publish_timestamp": event.publish_timestamp or 0,
        "sighting_timestamp": event.sighting_timestamp,
        "disable_correlation": event.disable_correlation or False,
        "extends_uuid": str(event.extends_uuid) if event.extends_uuid else None,
        "protected": event.protected or False,
        "deleted": event.deleted or False,
        "tags": [],
        "attributes": [],
        "objects": [],
        "organisation": org_dict,
        # When it was first written here (timestamp is the event's own, kept
        # from wherever it came from); never changed by updates.
        "created_at": int(time.time()),
        "source": source or event_source("local"),
        "@timestamp": datetime.fromtimestamp(ts).isoformat(),
    }

    client.index(index="misp-events", id=event_uuid, body=event_doc, refresh=True)
    tasks.handle_created_event.delay(event_uuid)

    return event_schemas.Event.model_validate(event_doc)


def create_event_from_pulled_event(
    pulled_event: MISPEvent, source: Optional[dict] = None
) -> event_schemas.Event:
    client = get_opensearch_client()
    event_uuid = str(pulled_event.uuid)
    ts = int(pulled_event.timestamp.timestamp())

    event_doc = {
        "uuid": event_uuid,
        "org_id": pulled_event.org_id,
        "orgc_id": pulled_event.orgc_id or pulled_event.org_id,
        "date": pulled_event.date.isoformat() if hasattr(pulled_event.date, "isoformat") else str(pulled_event.date),
        "info": pulled_event.info,
        "user_id": pulled_event.user_id,
        "published": pulled_event.published or False,
        "analysis": int(pulled_event.analysis) if pulled_event.analysis is not None else 0,
        # Set by sync_event_counts once the attributes and objects are in. The
        # remote's own totals count things this instance may not have stored.
        "attribute_count": 0,
        "object_count": 0,
        "timestamp": ts,
        "distribution": int(pulled_event.distribution) if pulled_event.distribution is not None else 0,
        "sharing_group_id": int(pulled_event.sharing_group_id) if pulled_event.sharing_group_id and int(pulled_event.sharing_group_id) > 0 else None,
        "proposal_email_lock": getattr(pulled_event, "proposal_email_lock", False) or False,
        "locked": getattr(pulled_event, "locked", False) or False,
        "threat_level": int(pulled_event.threat_level_id) if pulled_event.threat_level_id else 4,
        "publish_timestamp": int(pulled_event.publish_timestamp.timestamp()),
        "disable_correlation": getattr(pulled_event, "disable_correlation", False) or False,
        "extends_uuid": str(pulled_event.extends_uuid) if getattr(pulled_event, "extends_uuid", None) else None,
        "protected": getattr(pulled_event, "protected", False) or False,
        "deleted": getattr(pulled_event, "deleted", False) or False,
        "tags": [],
        "attributes": [],
        "objects": [],
        "organisation": None,
        "sharing_group": None,
        # When it was first written here (timestamp is the event's own, kept
        # from wherever it came from); never changed by updates.
        "created_at": int(time.time()),
        "source": source,
        "@timestamp": datetime.fromtimestamp(ts).isoformat(),
    }

    client.index(index="misp-events", id=event_uuid, body=event_doc, refresh=True)
    tasks.handle_created_event.delay(event_uuid)

    return event_schemas.Event.model_validate(event_doc)


def update_event_from_pulled_event(
    existing_event: event_schemas.Event,
    pulled_event: MISPEvent,
    source: Optional[dict] = None,
) -> event_schemas.Event:
    client = get_opensearch_client()
    event_uuid = str(existing_event.uuid)
    ts = int(pulled_event.timestamp.timestamp())

    patch = {
        "date": pulled_event.date.isoformat() if hasattr(pulled_event.date, "isoformat") else str(pulled_event.date),
        "info": pulled_event.info,
        "published": pulled_event.published or False,
        "analysis": int(pulled_event.analysis) if pulled_event.analysis is not None else 0,
        # The counts are left to sync_event_counts, which runs after the
        # attributes and objects of this pull have been applied.
        "timestamp": ts,
        "distribution": int(pulled_event.distribution) if pulled_event.distribution is not None else 0,
        "sharing_group_id": int(pulled_event.sharing_group_id) if pulled_event.sharing_group_id and int(pulled_event.sharing_group_id) > 0 else None,
        "threat_level": int(pulled_event.threat_level_id) if pulled_event.threat_level_id else 4,
        "disable_correlation": pulled_event.disable_correlation or False,
        "extends_uuid": str(pulled_event.extends_uuid) if getattr(pulled_event, "extends_uuid", None) else None,
        "@timestamp": datetime.fromtimestamp(ts).isoformat(),
    }
    if source:
        patch["source"] = source

    client.update(index="misp-events", id=event_uuid, body={"doc": patch}, refresh=True)
    indicators_repository.mark_event_changed(event_uuid)
    tasks.handle_updated_event.delay(event_uuid)

    return get_event_from_opensearch(UUID(event_uuid))


def create_event_from_fetched_event(
    db: Session,
    fetched_event: MISPEvent,
    Orgc: MISPOrganisation,
    feed: feed_models.Feed,
    user: user_schemas.User,
) -> event_schemas.Event:
    client = get_opensearch_client()
    event_uuid = str(fetched_event.uuid)
    ts = int(fetched_event.timestamp.timestamp())

    event_doc = {
        "uuid": event_uuid,
        "org_id": Orgc.id,
        "orgc_id": Orgc.id,
        "date": fetched_event.date.isoformat() if hasattr(fetched_event.date, "isoformat") else str(fetched_event.date),
        "info": fetched_event.info,
        "user_id": user.id,
        "published": fetched_event.published or False,
        "analysis": int(fetched_event.analysis) if fetched_event.analysis is not None else 0,
        # Set by sync_event_counts once the attributes and objects are in.
        "attribute_count": 0,
        "object_count": 0,
        "timestamp": ts,
        "distribution": feed.distribution.value if hasattr(feed.distribution, "value") else int(feed.distribution),
        "sharing_group_id": feed.sharing_group_id,
        "locked": (fetched_event.locked if hasattr(fetched_event, "locked") else False),
        "threat_level": int(fetched_event.threat_level_id) if fetched_event.threat_level_id else 4,
        "publish_timestamp": (
            int(fetched_event.publish_timestamp.timestamp())
            if getattr(fetched_event, "publish_timestamp", None)
            else ts
        ),
        "disable_correlation": getattr(fetched_event, "disable_correlation", False),
        "extends_uuid": (
            str(fetched_event.extends_uuid)
            if hasattr(fetched_event, "extends_uuid") and fetched_event.extends_uuid != ""
            else None
        ),
        "protected": False,
        "deleted": False,
        "proposal_email_lock": False,
        "tags": [],
        "attributes": [],
        "objects": [],
        "organisation": None,
        "sharing_group": None,
        # When it was first written here (timestamp is the event's own, kept
        # from wherever it came from); never changed by updates.
        "created_at": int(time.time()),
        "source": event_source("feed", feed.id, feed.name),
        "@timestamp": datetime.fromtimestamp(ts).isoformat(),
    }

    client.index(index="misp-events", id=event_uuid, body=event_doc, refresh=True)

    # process tags into OS event doc
    for tag in fetched_event.tags:
        db_tag = tags_repository.get_tag_by_name(db, tag.name)
        if db_tag is None:
            db_tag = tag_models.Tag(
                name=tag.name,
                colour=tag.colour,
                # Tags are shared vocabulary: whoever imports one first doesn't own it.
                org_id=None,
                user_id=None,
                local_only=getattr(tag, "local", False) or False,
            )
            db.add(db_tag)
            db.commit()
            db.refresh(db_tag)
        tags_repository.tag_event(db, event_schemas.Event.model_validate(event_doc), db_tag)

    return event_schemas.Event.model_validate(event_doc)


def update_event_from_fetched_event(
    db: Session,
    fetched_event: MISPEvent,
    Orgc: MISPOrganisation,
    feed: feed_models.Feed,
    user: user_schemas.User,
) -> event_schemas.Event:
    client = get_opensearch_client()
    event_uuid = str(fetched_event.uuid)

    existing = get_event_from_opensearch(UUID(event_uuid))
    if existing is None:
        logger.error(f"Event {event_uuid} not found in OpenSearch")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    ts = int(fetched_event.timestamp.timestamp())
    patch = {
        "date": fetched_event.date.isoformat() if hasattr(fetched_event.date, "isoformat") else str(fetched_event.date),
        "info": fetched_event.info,
        "published": fetched_event.published or False,
        "analysis": int(fetched_event.analysis) if fetched_event.analysis is not None else 0,
        "org_id": Orgc.id,
        "orgc_id": Orgc.id,
        "timestamp": ts,
        "distribution": feed.distribution.value if hasattr(feed.distribution, "value") else int(feed.distribution),
        "sharing_group_id": feed.sharing_group_id,
        "locked": (fetched_event.locked if hasattr(fetched_event, "locked") else False),
        "threat_level": int(fetched_event.threat_level_id) if fetched_event.threat_level_id else 4,
        "publish_timestamp": (
            int(fetched_event.publish_timestamp.timestamp())
            if getattr(fetched_event, "publish_timestamp", None)
            else ts
        ),
        "disable_correlation": getattr(fetched_event, "disable_correlation", False),
        "extends_uuid": (
            str(fetched_event.extends_uuid)
            if hasattr(fetched_event, "extends_uuid") and fetched_event.extends_uuid != ""
            else None
        ),
        "source": event_source("feed", feed.id, feed.name),
        "@timestamp": datetime.fromtimestamp(ts).isoformat(),
    }

    client.update(index="misp-events", id=event_uuid, body={"doc": patch}, refresh=True)
    indicators_repository.mark_event_changed(event_uuid)

    # process tags
    for tag in fetched_event.tags:
        db_tag = tags_repository.get_tag_by_name(db, tag.name)
        if db_tag is None:
            db_tag = tag_models.Tag(
                name=tag.name,
                colour=tag.colour,
                # Tags are shared vocabulary: whoever imports one first doesn't own it.
                org_id=None,
                user_id=None,
                local_only=getattr(tag, "local", False) or False,
            )
            db.add(db_tag)
            db.commit()
            db.refresh(db_tag)
        tags_repository.tag_event(db, existing, db_tag)

    return get_event_from_opensearch(UUID(event_uuid))


def update_event(db: Session, event_uuid: UUID, event: event_schemas.EventUpdate) -> event_schemas.Event:
    client = get_opensearch_client()
    os_event = get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    patch = event.model_dump(exclude_unset=True)
    for k, v in list(patch.items()):
        if hasattr(v, "value"):
            patch[k] = v.value

    # An edit takes a published event back to unpublished (as in MISP), unless
    # the edit sets the published state itself.
    patch.setdefault("published", False)

    client.update(index="misp-events", id=str(os_event.uuid), body={"doc": patch}, refresh=True)
    indicators_repository.mark_event_changed(os_event.uuid)
    tasks.handle_updated_event.delay(str(os_event.uuid))

    return get_event_from_opensearch(os_event.uuid)


def delete_event(db: Session, event_uuid: UUID, force: bool = False) -> None:
    client = get_opensearch_client()
    os_event = get_event_from_opensearch(event_uuid)
    if os_event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    event_uuid = str(os_event.uuid)

    if force:
        tasks.delete_indexed_event(event_uuid)
        return

    # Soft delete: mark deleted=True in OS but keep the document so it remains searchable
    client.update(index="misp-events", id=event_uuid, body={"doc": {"deleted": True}}, refresh=True)
    mark_event_contents_deleted(event_uuid)

    # Correlations are derived and point at the event from both sides.
    correlations_repository.delete_event_correlations(event_uuid)
    # Its indicators drop it at the next sync, not the next hourly rebuild.
    indicators_repository.mark_event_changed(event_uuid)


def mark_event_contents_deleted(event_uuid: str) -> int:
    """Mark a deleted event's attributes and objects deleted too.

    Searches, exports and outputs leave out deleted attributes and objects;
    they don't look up whether the event holding them was deleted. Returns
    how many documents were marked.
    """
    client = get_opensearch_client()
    marked = 0
    for index in ("misp-attributes", "misp-objects"):
        response = client.update_by_query(
            index=index,
            body={
                "query": {
                    "bool": {
                        "filter": [{"term": {"event_uuid": str(event_uuid)}}],
                        "must_not": [{"term": {"deleted": True}}],
                    }
                },
                "script": {"source": "ctx._source.deleted = true", "lang": "painless"},
            },
            conflicts="proceed",
            refresh=True,
            ignore=[404],
        )
        marked += response.get("updated", 0)
    return marked


def count_event_attributes(event_uuid: str) -> int:
    """Attributes currently indexed for an event, those inside objects included."""
    return get_opensearch_client().count(
        index="misp-attributes",
        body={
            "query": {
                "bool": {
                    "must": [{"term": {"event_uuid": str(event_uuid)}}],
                    "must_not": [{"term": {"deleted": True}}],
                }
            }
        },
    )["count"]


def count_event_objects(event_uuid: str) -> int:
    return get_opensearch_client().count(
        index="misp-objects",
        body={
            "query": {
                "bool": {
                    "must": [{"term": {"event_uuid": str(event_uuid)}}],
                    "must_not": [{"term": {"deleted": True}}],
                }
            }
        },
    )["count"]


def sync_event_counts(event_uuid: str) -> dict:
    """Set an event's attribute and object counts from what is actually indexed.

    Ingest owns these numbers rather than the per attribute increments: a feed
    can create tens of thousands of attributes, and counting them one background
    task at a time leaves the event reading zero for as long as the queue takes
    to drain, then lands on a total nothing reconciles.

    Recounting also stays right where a payload total would not: attributes the
    ingest skipped as duplicates, re-fetches that add to an existing event, and
    anything an earlier run lost.
    """
    attribute_count = count_event_attributes(event_uuid)
    object_count = count_event_objects(event_uuid)

    try:
        get_opensearch_client().update(
            index="misp-events",
            id=str(event_uuid),
            body={
                "doc": {
                    "attribute_count": attribute_count,
                    "object_count": object_count,
                }
            },
            refresh=True,
        )
    except NotFoundError:
        logger.warning("sync_event_counts: event %s is not indexed", event_uuid)

    return {"attribute_count": attribute_count, "object_count": object_count}


def increment_attribute_count(db: Session, event_uuid: str, attributes_count: int = 1) -> None:
    client = get_opensearch_client()
    client.update(
        index="misp-events",
        id=event_uuid,
        body={"script": {"source": "ctx._source.attribute_count += params.count", "lang": "painless", "params": {"count": attributes_count}}},
        retry_on_conflict=5,
        refresh=True,
    )


def decrement_attribute_count(db: Session, event_uuid: str, attributes_count: int = 1) -> None:
    client = get_opensearch_client()
    client.update(
        index="misp-events",
        id=event_uuid,
        body={"script": {"source": "if (ctx._source.attribute_count > 0) { ctx._source.attribute_count -= params.count; }", "lang": "painless", "params": {"count": attributes_count}}},
        retry_on_conflict=5,
        refresh=True,
    )


def increment_object_count(db: Session, event_uuid: str, objects_count: int = 1) -> None:
    client = get_opensearch_client()
    client.update_by_query(
        index="misp-events",
        body={
            "script": {"source": f"ctx._source.object_count += {objects_count}", "lang": "painless"},
            "query": {"term": {"uuid.keyword": event_uuid}},
        },
        refresh=True,
    )


def decrement_object_count(db: Session, event_uuid: str, objects_count: int = 1) -> None:
    client = get_opensearch_client()
    client.update_by_query(
        index="misp-events",
        body={
            "script": {"source": "if (ctx._source.object_count > 0) { ctx._source.object_count -= 1; } else { ctx._source.object_count = 0; }", "lang": "painless"},
            "query": {"term": {"uuid.keyword": event_uuid}},
        },
        refresh=True,
    )


def publish_event(event: event_schemas.Event) -> event_schemas.Event:
    client = get_opensearch_client()
    if event.published:
        return event

    patch = {"published": True, "publish_timestamp": int(time.time())}
    client.update(index="misp-events", id=str(event.uuid), body={"doc": patch}, refresh=True)

    tasks.handle_published_event.delay(str(event.uuid))

    return get_event_from_opensearch(event.uuid)


def mark_event_modified(event_uuid) -> None:
    """Take an event back to unpublished after a user changed its content.

    As in MISP: adding, editing, deleting or tagging an event's attributes or
    objects, or editing the event, leaves the change unshared (no push, no
    sinks) until someone publishes the event again. Called from the API's
    edit endpoints only; pulls and feeds keep the published state they bring.

    Unlike ``unpublish_event`` this is a side effect of an edit, not an
    unpublish action, so it fires no "unpublished" notifications or reactor
    triggers. One scripted update, and a no-op when already unpublished.
    """
    if event_uuid is None:
        return
    get_opensearch_client().update(
        index="misp-events",
        id=str(event_uuid),
        body={
            "script": {
                "lang": "painless",
                "source": (
                    "if (ctx._source.published == true) "
                    "{ ctx._source.published = false } else { ctx.op = 'noop' }"
                ),
            }
        },
        refresh=True,
        ignore=[404],
    )


def unpublish_event(event: event_schemas.Event) -> event_schemas.Event:
    client = get_opensearch_client()
    if not event.published:
        return event

    client.update(index="misp-events", id=str(event.uuid), body={"doc": {"published": False}}, refresh=True)

    tasks.handle_unpublished_event.delay(str(event.uuid))

    return get_event_from_opensearch(event.uuid)


def toggle_event_correlation(event: event_schemas.Event) -> event_schemas.Event:
    client = get_opensearch_client()
    new_val = not event.disable_correlation

    client.update(
        index="misp-events",
        id=str(event.uuid),
        body={"doc": {"disable_correlation": new_val}},
        refresh=True,
    )

    tasks.handle_toggled_event_correlation.delay(str(event.uuid), new_val)

    return get_event_from_opensearch(event.uuid)


def import_data(db: Session, event: event_schemas.Event, data: dict):

    total_imported_attributes = 0
    total_attributes = 0

    with attributes_repository.bulk_ingest():
        total_imported_attributes, total_attributes = _import_attributes(
            db, event, data
        )

    sync_event_counts(str(event.uuid))

    return {
        "message": f"Imported {total_imported_attributes} out of {total_attributes} attributes.",
        "imported_attributes": total_imported_attributes,
        "total_attributes": total_attributes,
        "failed_attributes": total_attributes - total_imported_attributes,
        "event_uuid": str(event.uuid),
    }


def _import_attributes(db: Session, event: event_schemas.Event, data: dict):

    total_imported_attributes = 0
    total_attributes = 0

    if "attributes" in data:
        total_attributes = len(data["attributes"])

        for raw_attribute in data["attributes"]:
            try:
                attribute = attribute_schemas.AttributeCreate(
                    event_uuid=event.uuid,
                    category=raw_attribute.get("category", "External analysis"),
                    type=raw_attribute["type"],
                    value=raw_attribute["value"],
                    distribution=event_schemas.DistributionLevel.INHERIT_EVENT,
                )
                attributes_repository.create_attribute(db, attribute)
                total_imported_attributes += 1
            except Exception as e:
                logger.error(f"Error importing attribute: {e}")
                continue

    return total_imported_attributes, total_attributes


def get_event_vulnerabilities(
    db: Session,
    event_uuid: str,
) -> list[vulnerability_schemas.Vulnerability]:

    vulnerability_attributes = attributes_repository.get_vulnerability_attributes(
        db, event_uuid=event_uuid
    )

    vulnerabilities = []
    for attribute in vulnerability_attributes:
        vuln_meta = vulnerability_lookup(attribute.value)
        detection_rules = rulezet_lookup(attribute.value)

        vulnerability = vulnerability_schemas.Vulnerability(
            vuln_id=attribute.value,
            attribute_uuid=attribute.uuid,
            description=vuln_meta.get("description", attribute.comment),
            severity=vuln_meta.get("severity", None),
            references=vuln_meta.get("references", None),
            impacted_products=vuln_meta.get("impacted_products", None),
            detection_rules=detection_rules if detection_rules else None,
        )
        vulnerabilities.append(vulnerability)

    return vulnerabilities
