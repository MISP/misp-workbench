"""The Flowintel cases Flowintel sinks keep, both ways.

Out: ``deliver`` puts an event's records into its case, opening the case the
first time and adding only what is new after that.

Back: ``poll_outcomes`` reads the cases that were completed since it last
looked, and reports the verdicts given on what the sink sent as sightings:

- an attribute whose comment says ``verdict:benign`` (or ``verdict:fp``), or
  that went flagged for IDS and had the flag cleared, was benign: a
  false-positive sighting, which feeds false-positive feedback;
- one whose comment says ``verdict:malicious`` was confirmed: a positive
  sighting. With ``confirm_flagged``, so is any still flagged for IDS.

Flowintel has no webhooks, so completion is polled (``flowintel-outcomes``).
"""

import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import engine
from app.models import flowintel as flowintel_models
from app.models import organisation as organisation_models
from app.models import sink as sink_models
from app.services.opensearch import get_opensearch_client
from app.services.sinks import flowintel as fi

logger = logging.getLogger(__name__)

POSITIVE = "positive"
FALSE_POSITIVE = "false-positive"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _object_templates(object_uuids: set) -> dict:
    """The workbench objects' names and template uuids, by object uuid."""
    if not object_uuids:
        return {}
    response = get_opensearch_client().mget(
        index="misp-objects",
        body={"ids": sorted(object_uuids)},
        _source=["name", "template_uuid"],
    )
    return {doc["_id"]: doc["_source"] for doc in response["docs"] if doc.get("found")}


def _open_case(client: fi.FlowintelClient, config: dict, event: dict) -> int:
    """A new case for ``event``, or the one already titled after it."""
    title = fi.case_title(event)
    existing = client.case_by_title(title)
    if existing and existing.get("ticket_id") == event.get("uuid"):
        return int(existing["id"])

    tags, clusters = fi.labels(event)
    details = {
        "description": fi.case_description(event, config.get("workbench_url")),
        "tags": tags,
        "clusters": clusters,
        "is_private": bool(config.get("private")),
        "ticket_id": event.get("uuid"),
    }
    try:
        if config.get("template_id"):
            case_id = client.create_case_from_template(config["template_id"], title)
            client.edit_case(case_id, details)
        else:
            case_id = client.create_case({"title": title, **details})
    except fi.FlowintelError as error:
        # Opened meanwhile by another delivery of the same event.
        if error.detail != "Title already exist":
            raise
        existing = client.case_by_title(title)
        # Only ever this event's case.
        if not existing or existing.get("ticket_id") != event.get("uuid"):
            raise
        return int(existing["id"])

    for task in config.get("tasks") or []:
        client.create_task(case_id, task)
    return case_id


def _case(
    db: Session, client: fi.FlowintelClient, sink_id: int, config: dict, event: dict
) -> flowintel_models.FlowintelCase:
    link = db.scalars(
        select(flowintel_models.FlowintelCase)
        .filter_by(sink_id=sink_id, event_uuid=event["uuid"])
        .limit(1)
    ).first()
    if link is not None and client.case(link.case_id) is not None:
        return link
    case_id = _open_case(client, config, event)
    if link is None:
        link = flowintel_models.FlowintelCase(
            sink_id=sink_id,
            event_uuid=event["uuid"],
            created_at=_now(),
        )
        db.add(link)
    # A case deleted in Flowintel is opened again, from scratch.
    link.case_id = case_id
    link.title = fi.case_title(event)
    link.sent = {"attributes": {}, "objects": {}}
    link.completed = False
    link.outcome = None
    link.outcome_finish_date = None
    db.commit()
    return link


def deliver(
    client: fi.FlowintelClient,
    sink_id: int,
    config: dict,
    event_uuid: str,
    records: list[dict],
) -> None:
    """Put one event's records into its case: what the case holds already
    (by type and value, per object) is not added again."""
    event = dict(records[0]["event"], uuid=event_uuid)
    with Session(engine) as db:
        link = _case(db, client, sink_id, config, event)
        case_id = link.case_id
        sent = {
            "attributes": dict((link.sent or {}).get("attributes") or {}),
            "objects": dict((link.sent or {}).get("objects") or {}),
        }

        standalone = {
            fi.key(a.get("type"), a.get("value")) for a in client.attributes(case_id)
        }
        case_objects = {int(o["object_id"]): o for o in client.objects(case_id)}

        loose, grouped = [], {}
        for record in records:
            if record.get("object_uuid"):
                grouped.setdefault(record["object_uuid"], []).append(record)
            else:
                loose.append(record)

        for record in loose:
            k = fi.key(record.get("type"), record.get("value"))
            if k not in standalone:
                client.create_attribute(case_id, fi.attribute(record))
                standalone.add(k)
            sent["attributes"][k] = bool(record.get("to_ids"))

        templates = _object_templates(set(grouped))
        for object_uuid, members in grouped.items():
            template = templates.get(object_uuid)
            object_id = sent["objects"].get(object_uuid)
            if object_id is not None and int(object_id) in case_objects:
                held = {
                    fi.key(a.get("type"), a.get("value"))
                    for a in case_objects[int(object_id)].get("attributes") or []
                }
                new = [
                    m
                    for m in members
                    if fi.key(m.get("type"), m.get("value")) not in held
                ]
                if new:
                    client.add_object_attributes(
                        case_id,
                        int(object_id),
                        [fi.attribute(m, m.get("object_relation")) for m in new],
                    )
            elif template and template.get("template_uuid"):
                before = set(case_objects)
                client.create_object(
                    case_id,
                    template.get("name"),
                    template["template_uuid"],
                    [fi.attribute(m, m.get("object_relation")) for m in members],
                )
                case_objects = {int(o["object_id"]): o for o in client.objects(case_id)}
                created = set(case_objects) - before
                if created:
                    sent["objects"][object_uuid] = max(created)
            else:
                # No template to build the object from: its attributes go in
                # on their own.
                for m in members:
                    k = fi.key(m.get("type"), m.get("value"))
                    if k not in standalone:
                        client.create_attribute(case_id, fi.attribute(m))
                        standalone.add(k)
            for m in members:
                sent["attributes"][fi.key(m.get("type"), m.get("value"))] = bool(
                    m.get("to_ids")
                )

        link.sent = sent
        link.updated_at = _now()
        db.commit()


# ── Verdicts back ───────────────────────────────────────────────────────────


def _verdict(attribute: dict, sent_flagged: bool, confirm_flagged: bool):
    match = fi.VERDICT.search(attribute.get("comment") or "")
    if match:
        word = match.group(1).lower().replace(" ", "-")
        if word in ("benign", "false-positive", "falsepositive", "fp"):
            return FALSE_POSITIVE
        return POSITIVE
    flagged = bool(attribute.get("ids_flag"))
    if sent_flagged and not flagged:
        return FALSE_POSITIVE
    if confirm_flagged and flagged:
        return POSITIVE
    return None


def verdicts(link, attributes: list[dict], confirm_flagged: bool) -> dict:
    """``"type|value"`` -> sighting type, for what the sink sent and has not
    reported on yet the same way."""
    sent = (link.sent or {}).get("attributes") or {}
    reported = link.outcome or {}
    found = {}
    for attribute in attributes:
        k = fi.key(attribute.get("type"), attribute.get("value"))
        if k not in sent:
            continue
        verdict = _verdict(attribute, sent[k], confirm_flagged)
        if verdict and reported.get(k) != verdict:
            # A false positive anywhere in the case outweighs a confirmation.
            if found.get(k) != FALSE_POSITIVE:
                found[k] = verdict
    return found


def _reporter(db: Session):
    """Sightings are reported as the local organisation's."""
    organisation = db.scalars(
        select(organisation_models.Organisation)
        .where(organisation_models.Organisation.local.is_(True))
        .order_by(organisation_models.Organisation.id)
        .limit(1)
    ).first()
    return SimpleNamespace(
        organisation=SimpleNamespace(
            name=organisation.name if organisation else "misp-workbench"
        )
    )


def poll_sink(db: Session, sink: sink_models.Sink) -> int:
    """Read this sink's newly completed cases; returns the sightings made."""
    from app.repositories import sightings as sightings_repository

    config = sink.config or {}
    links = db.scalars(
        select(flowintel_models.FlowintelCase).filter_by(sink_id=sink.id)
    ).all()
    if not links:
        return 0
    client = fi.FlowintelClient(config)
    made = 0
    try:
        completed = {
            int(case["id"]): case
            for case in client.call("GET", "/case/completed").get("cases", [])
        }
        for link in links:
            case = completed.get(link.case_id)
            if case is None:
                if link.completed:
                    # Reopened: its next completion is read again.
                    link.completed = False
                    link.updated_at = _now()
                continue
            finish = case.get("finish_date") or ""
            if link.completed and link.outcome_finish_date == finish:
                continue
            attributes = list(client.attributes(link.case_id))
            for obj in client.objects(link.case_id):
                attributes.extend(obj.get("attributes") or [])
            found = verdicts(link, attributes, bool(config.get("confirm_flagged")))
            if found:
                now = _now().timestamp()
                sightings_repository.create_sightings(
                    _reporter(db),
                    [
                        {
                            "value": k.split("|", 1)[1],
                            "type": verdict,
                            "timestamp": now,
                            "event_uuid": link.event_uuid,
                            "observer": {
                                "source": f"Flowintel case {link.case_id}",
                                "name": sink.name,
                            },
                        }
                        for k, verdict in found.items()
                    ],
                )
                made += len(found)
            link.outcome = {**(link.outcome or {}), **found}
            link.completed = True
            link.outcome_finish_date = finish
            link.outcome_at = _now()
            link.updated_at = _now()
        db.commit()
    finally:
        client.close()
    return made


def feedback_sinks(db: Session) -> list[int]:
    return [
        sink.id
        for sink in db.scalars(
            select(sink_models.Sink).filter_by(type="flowintel", enabled=True)
        )
        if (sink.config or {}).get("feedback", True)
    ]


def links_for_event(db: Session, event_uuid: str) -> list[dict]:
    """The cases an event has, one per Flowintel sink: the link back."""
    rows = db.execute(
        select(flowintel_models.FlowintelCase, sink_models.Sink)
        .join(
            sink_models.Sink,
            sink_models.Sink.id == flowintel_models.FlowintelCase.sink_id,
        )
        .where(flowintel_models.FlowintelCase.event_uuid == event_uuid)
    ).all()
    return [
        {
            "sink_id": sink.id,
            "sink_name": sink.name,
            "case_id": link.case_id,
            "url": f"{sink.config['url'].rstrip('/')}/case/{link.case_id}",
            "title": link.title,
            "completed": link.completed,
            "attributes": len(((link.sent or {}).get("attributes") or {})),
            "outcome": link.outcome or {},
            "updated_at": link.updated_at or link.created_at,
        }
        for link, sink in rows
    ]


def get_link(
    db: Session, sink_id: int, event_uuid: str
) -> Optional[flowintel_models.FlowintelCase]:
    return db.scalars(
        select(flowintel_models.FlowintelCase)
        .filter_by(sink_id=sink_id, event_uuid=event_uuid)
        .limit(1)
    ).first()
