"""Render indicator records into each sink protocol's wire format.

A *record* is the protocol-neutral view of one attribute and its event, built
by :func:`build_record`. Every formatter is a pure function of records and
sink config, so they can be tested without a network.
"""

import json
from datetime import datetime, timezone
from typing import Iterable, Optional

PRODUCT = "misp-workbench"
PRODUCT_VERSION = "1.0"

# MISP attribute type -> CEF extension key holding the value, so SIEM field
# extraction (src/dst/dhost/request/fileHash) works without custom parsing.
CEF_VALUE_KEYS = {
    "ip-src": "src",
    "ip-dst": "dst",
    "domain": "dhost",
    "hostname": "dhost",
    "url": "request",
    "uri": "request",
    "filename": "fname",
    "md5": "fileHash",
    "sha1": "fileHash",
    "sha256": "fileHash",
    "sha512": "fileHash",
    "email-src": "suser",
    "email-dst": "duser",
}

# MISP threat level (1 high … 4 undefined) -> CEF severity (0-10).
CEF_SEVERITY = {1: 8, 2: 5, 3: 3, 4: 1}


def tag_names(tags) -> list[str]:
    return [t.get("name") for t in tags or [] if isinstance(t, dict) and t.get("name")]


def build_record(attribute: dict, event: dict) -> dict:
    """One attribute with the event context a SIEM needs to triage it."""
    organisation = event.get("organisation") or {}
    return {
        "uuid": attribute.get("uuid"),
        "type": attribute.get("type"),
        "category": attribute.get("category"),
        "value": attribute.get("value"),
        "to_ids": bool(attribute.get("to_ids")),
        "comment": attribute.get("comment") or "",
        "timestamp": attribute.get("timestamp"),
        "first_seen": attribute.get("first_seen"),
        "last_seen": attribute.get("last_seen"),
        "object_uuid": attribute.get("object_uuid"),
        "object_relation": attribute.get("object_relation"),
        "tags": tag_names(attribute.get("tags"))
        + [
            f'workbench:validation="{issue}"'
            for issue in attribute.get("validation_issues") or []
        ],
        "event": {
            "uuid": event.get("uuid"),
            "info": event.get("info"),
            "date": (str(event.get("date") or "")[:10]) or None,
            "threat_level_id": event.get("threat_level"),
            "analysis": event.get("analysis"),
            "publish_timestamp": event.get("publish_timestamp"),
            "org": organisation.get("name"),
            "tags": tag_names(event.get("tags")),
        },
    }


_NO_EVENT = {
    "uuid": None,
    "info": None,
    "date": None,
    "threat_level_id": None,
    "analysis": None,
    "publish_timestamp": None,
    "org": None,
    "tags": [],
}


def indicator_record(indicator: dict, action: str = "add") -> dict:
    """A consolidated indicator as a record, for membership sync.

    ``action`` is add: the consumer adds (or refreshes) the value.
    """
    categories = indicator.get("categories") or []
    base = {
        "uuid": indicator.get("uuid"),
        "type": indicator.get("type"),
        "category": categories[0] if categories else None,
        "value": indicator.get("value"),
        "to_ids": bool(indicator.get("to_ids")),
        "comment": "",
        "timestamp": indicator.get("last_seen"),
        "first_seen": indicator.get("first_seen"),
        "last_seen": indicator.get("last_seen"),
        "object_uuid": None,
        "object_relation": None,
        "tags": [],
        "event": dict(_NO_EVENT),
    }
    return {**with_indicator(base, indicator), "action": action}


def removal_record(removal: dict) -> dict:
    """A value to take out (``action: remove``), with why it left."""
    return {
        "uuid": removal.get("uuid"),
        "type": removal.get("type"),
        "category": None,
        "value": removal.get("value"),
        "to_ids": False,
        "comment": "",
        "timestamp": None,
        "first_seen": None,
        "last_seen": None,
        "object_uuid": None,
        "object_relation": None,
        "tags": [],
        "event": dict(_NO_EVENT),
        "action": "remove",
        "reason": removal.get("reason"),
        "indicator": {"uuid": removal.get("uuid")},
    }


def with_indicator(record: dict, indicator: dict) -> dict:
    """The record of an attribute, carrying its consolidated indicator.

    Its tags become the indicator's merged tags (those of every attribute and
    event carrying the value) on top of its own, so tag filters judge the
    value, not the one attribute. The indicator's local tags that no source
    gives it are kept apart, in ``local_tags``: filters see them, payloads
    don't. Its own are kept: the indicator may predate
    a tag just added to the attribute, and a filter must still see that tag.
    """
    sightings = indicator.get("sightings") or {}
    # Not the tags only analysts gave it: those stay out of what is sent
    # (see indicator_tags), and only count in the sink's filters
    # (filter_tags). One a source reports too is the source's, and is sent.
    local = set(indicator.get("local_only_tags") or [])
    derived = [t for t in indicator.get("tags") or [] if t not in local]
    tags = list(dict.fromkeys([*record["tags"], *derived]))
    return {
        **record,
        "tags": tags,
        "local_tags": sorted(local),
        "indicator": {
            "uuid": indicator.get("uuid"),
            "score": indicator.get("score"),
            "first_seen": indicator.get("first_seen"),
            "last_seen": indicator.get("last_seen"),
            "attribute_count": indicator.get("attribute_count"),
            "event_count": indicator.get("event_count"),
            "tlp": indicator.get("tlp"),
            "galaxies": list(indicator.get("galaxies") or []),
            "sources": [s.get("name") for s in indicator.get("sources") or []],
            "organisations": [
                o.get("name") for o in indicator.get("organisations") or []
            ],
            "sightings": {
                "positive": sightings.get("positive", 0),
                "false_positive": sightings.get("false_positive", 0),
                "expiration": sightings.get("expiration", 0),
            },
        },
    }


def all_tags(record: dict) -> list[str]:
    return record["tags"] + record["event"]["tags"]


def filter_tags(record: dict) -> list[str]:
    """The tags a sink's filters judge: those sent, and the indicator's
    local tags, which are not."""
    return all_tags(record) + list(record.get("local_tags") or [])


def _event_time(record: dict) -> float:
    return float(record.get("timestamp") or datetime.now(timezone.utc).timestamp())


# ── Splunk HEC ────────────────────────────────────────────────────────────


def splunk_hec_body(records: Iterable[dict], config: dict) -> str:
    """HEC batch: event objects concatenated in one request body."""
    lines = []
    for record in records:
        envelope = {
            "time": _event_time(record),
            "host": PRODUCT,
            "source": config.get("source") or PRODUCT,
            "sourcetype": config.get("sourcetype") or "misp:attribute",
            "event": record,
        }
        if config.get("index"):
            envelope["index"] = config["index"]
        lines.append(json.dumps(envelope, default=str))
    return "\n".join(lines)


# ── GELF ──────────────────────────────────────────────────────────────────


def gelf_message(record: dict) -> dict:
    """GELF 1.1; MISP fields become ``_misp_*`` additional fields."""
    event = record["event"]
    message = {
        "version": "1.1",
        "host": PRODUCT,
        "short_message": f"MISP indicator {record['type']}: {record['value']}",
        "timestamp": _event_time(record),
        "level": 6,
        "_misp_attribute_uuid": record["uuid"],
        "_misp_type": record["type"],
        "_misp_category": record["category"],
        "_misp_value": record["value"],
        "_misp_to_ids": int(record["to_ids"]),
        "_misp_comment": record["comment"],
        "_misp_tags": ",".join(all_tags(record)),
        "_misp_event_uuid": event["uuid"],
        "_misp_event_info": event["info"],
        "_misp_event_org": event["org"],
        "_misp_threat_level_id": event["threat_level_id"],
    }
    if record.get("action"):
        message["_misp_action"] = record["action"]
        message["_misp_removal_reason"] = record.get("reason")
        if record["action"] == "remove":
            message["short_message"] = (
                f"MISP indicator removed {record['type']}: {record['value']}"
            )
    indicator = record.get("indicator")
    if indicator and record.get("action") != "remove":
        message.update(
            {
                "_misp_indicator_uuid": indicator["uuid"],
                "_misp_score": indicator["score"],
                "_misp_first_seen": indicator["first_seen"],
                "_misp_last_seen": indicator["last_seen"],
                "_misp_event_count": indicator["event_count"],
                "_misp_tlp": indicator["tlp"],
                "_misp_sources": ",".join(str(s) for s in indicator["sources"]),
                "_misp_sightings": indicator["sightings"]["positive"],
                "_misp_false_positives": indicator["sightings"]["false_positive"],
            }
        )
    # GELF drops null additional fields at best and rejects them at worst.
    return {k: v for k, v in message.items() if v is not None and v != ""}


def gelf_frames(records: Iterable[dict]) -> bytes:
    """GELF TCP: one JSON message per frame, each terminated by a null byte."""
    return b"".join(
        json.dumps(gelf_message(r), default=str).encode("utf-8") + b"\0"
        for r in records
    )


# ── Syslog / CEF ──────────────────────────────────────────────────────────


def _cef_header(value) -> str:
    return str(value).replace("\\", "\\\\").replace("|", "\\|")


def _cef_extension(value) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def cef_message(record: dict) -> str:
    event = record["event"]
    severity = CEF_SEVERITY.get(event.get("threat_level_id"), 1)
    extension = {
        "rt": int(_event_time(record) * 1000),
        "msg": event.get("info"),
        "cs1Label": "mispValue",
        "cs1": record["value"],
        "cs2Label": "mispType",
        "cs2": record["type"],
        "cs3Label": "mispCategory",
        "cs3": record["category"],
        "cs4Label": "mispEventUuid",
        "cs4": event.get("uuid"),
        "cs5Label": "mispTags",
        "cs5": ",".join(all_tags(record)),
        "cs6Label": "mispAttributeUuid",
        "cs6": record["uuid"],
        "cn1Label": "mispToIds",
        "cn1": int(record["to_ids"]),
    }
    if record.get("action"):
        # CEF's deviceAction; the reason a removal happened goes with it.
        extension["act"] = record["action"]
        if record.get("reason"):
            extension["reason"] = record["reason"]
    indicator = record.get("indicator")
    if indicator and record.get("action") != "remove":
        extension.update(
            {
                "cn2Label": "mispEventCount",
                "cn2": indicator["event_count"],
                "cn3Label": "mispSightings",
                "cn3": indicator["sightings"]["positive"],
                "cfp1Label": "mispScore",
                "cfp1": indicator["score"],
            }
        )
    value_key = CEF_VALUE_KEYS.get(record["type"])
    if value_key:
        extension[value_key] = record["value"]
    rendered = " ".join(
        f"{key}={_cef_extension(value)}"
        for key, value in extension.items()
        if value not in (None, "")
    )
    header = "|".join(
        _cef_header(part)
        for part in (
            "CEF:0",
            "MISP",
            PRODUCT,
            PRODUCT_VERSION,
            f"misp:{record['type']}",
            "MISP indicator",
            severity,
        )
    )
    return f"{header}|{rendered}"


def syslog_line(record: dict, hostname: str, now: Optional[datetime] = None) -> str:
    """RFC 5424: ``<PRI>1 TIMESTAMP HOSTNAME APP-NAME PROCID MSGID SD MSG``.

    PRI 134 is facility local0, severity informational.
    """
    timestamp = (now or datetime.now(timezone.utc)).isoformat(timespec="milliseconds")
    host = (hostname or "-").replace(" ", "_")
    return (
        f"<134>1 {timestamp} {host} {PRODUCT} - misp-indicator - {cef_message(record)}"
    )


# ── Webhook ───────────────────────────────────────────────────────────────


def webhook_body(records: list[dict]) -> str:
    """One request per batch; the shared event context is sent once."""
    event = records[0]["event"] if records else {}
    attributes = [{k: v for k, v in r.items() if k != "event"} for r in records]
    return json.dumps(
        {"source": PRODUCT, "event": event, "attributes": attributes}, default=str
    )
