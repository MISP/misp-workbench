"""Flowintel cases, one per event.

Flowintel (https://github.com/flowintel/flowintel) is CIRCL's case management
platform. A Flowintel sink turns each event it is sent into a case:

- the case's title is the event's info, its description links back to the
  event, its ticket id is the event's uuid, and the event's taxonomy tags
  and galaxy clusters are set on it where Flowintel knows them;
- the event's attributes go in as MISP attributes, those of its objects as
  MISP objects;
- the tasks the sink names (or its case template's) are added to it.

Sending an event again adds what is new to its case instead of opening
another: the case is remembered (``FlowintelCase``), and what the case
already holds is never added twice. The way back, verdicts of completed
cases as sightings, is ``app.repositories.flowintel``.
"""

import logging
import re
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Optional

from app.services.sinks.transports import SinkDeliveryError, _HttpVerify

logger = logging.getLogger(__name__)

WHAT = "Flowintel"
TITLE_LENGTH = 255
# Unknown tags and clusters are dropped one by one, this many at most.
MAX_DROPPED = 50
_CREATED_ID = re.compile(r"id:\s*(\d+)")
_UNKNOWN = re.compile(r"^(Tag|Cluster|Galaxy|Custom tag) '(.*)' doesn't exist$")
_GALAXY_TAG = re.compile(r'^misp-galaxy:[^=]+="(.+)"$')
# An analyst's verdict on an attribute, in its comment in Flowintel.
VERDICT = re.compile(
    r"verdict\s*[:=]\s*(benign|false[- ]?positive|fp|malicious|true[- ]?positive|tp)",
    re.IGNORECASE,
)


class FlowintelError(SinkDeliveryError):
    """``detail`` is Flowintel's own message: matched on, never shown (the
    body is the endpoint's, whatever the sink's URL points at)."""

    def __init__(self, message: str, status: Optional[int] = None, detail=""):
        super().__init__(message)
        self.status = status
        self.detail = detail


class FlowintelClient:
    """Flowintel's REST API (``/api``), authenticated by a user's API key."""

    def __init__(self, config: dict):
        self.base = config["url"].rstrip("/") + "/api"
        self.verify = _HttpVerify(config)
        self.headers = {
            "X-API-KEY": config["api_key"],
            "Accept": "application/json",
        }

    def call(self, method: str, path: str, ok=(200, 201), **kwargs):
        from app.services.sinks import vendors

        response = vendors.request(
            method,
            f"{self.base}{path}",
            WHAT,
            self.verify.value,
            ok=tuple(ok) + (400, 403, 404),
            headers=self.headers,
            **kwargs,
        )
        try:
            body = response.json() if response.content else {}
        except ValueError:
            raise FlowintelError(
                f"{WHAT} answered {path} with something other than JSON "
                "(is the URL Flowintel's?)",
                response.status_code,
            )
        if response.status_code not in ok:
            message = body.get("message") if isinstance(body, dict) else None
            raise FlowintelError(
                f"{WHAT} {path}: HTTP {response.status_code}",
                response.status_code,
                str(message or ""),
            )
        return body

    # ── Cases ──────────────────────────────────────────────────────────────

    def case(self, case_id: int) -> Optional[dict]:
        try:
            return self.call("GET", f"/case/{case_id}")
        except FlowintelError as error:
            if error.status == 404:
                return None
            raise

    def case_by_title(self, title: str) -> Optional[dict]:
        try:
            return self.call("POST", "/case/title", json={"title": title})
        except FlowintelError as error:
            if error.status == 404:
                return None
            raise

    def _with_known_labels(self, method: str, path: str, payload: dict, ok=(200, 201)):
        """Send ``payload``, leaving out the tags and clusters Flowintel
        refuses as unknown (it takes MISP taxonomies and galaxies, but an
        instance may not have them all)."""
        payload = dict(payload)
        for _ in range(MAX_DROPPED):
            try:
                return self.call(method, path, ok=ok, json=payload)
            except FlowintelError as error:
                match = _UNKNOWN.match(error.detail)
                if error.status != 400 or not match:
                    raise
                field = {
                    "Tag": "tags",
                    "Cluster": "clusters",
                    "Galaxy": "galaxies",
                    "Custom tag": "custom_tags",
                }[match.group(1)]
                remaining = [v for v in payload.get(field, []) if v != match.group(2)]
                if remaining == payload.get(field, []):
                    raise
                payload[field] = remaining
        raise FlowintelError(f"{WHAT} refused too many tags")

    def create_case(self, payload: dict) -> int:
        body = self._with_known_labels("POST", "/case/create", payload)
        return int(body["case_id"])

    def create_case_from_template(self, template_id: int, title: str) -> int:
        body = self.call(
            "POST",
            f"/templating/create_case_from_template/{template_id}",
            json={"title": title},
        )
        match = _CREATED_ID.search(str(body.get("message") or ""))
        if not match:
            raise FlowintelError(f"{WHAT} created no case from template {template_id}")
        return int(match.group(1))

    def edit_case(self, case_id: int, payload: dict) -> None:
        self._with_known_labels("POST", f"/case/{case_id}/edit", payload)

    def create_task(self, case_id: int, title: str) -> None:
        self.call("POST", f"/case/{case_id}/create_task", json={"title": title})

    # ── MISP objects and attributes ─────────────────────────────────────────

    def objects(self, case_id: int) -> list[dict]:
        return self.call("GET", f"/case/{case_id}/get_case_misp_object").get(
            "misp-object", []
        )

    def attributes(self, case_id: int) -> list[dict]:
        return self.call("GET", f"/case/{case_id}/get_case_misp_attributes").get(
            "attributes", []
        )

    def create_attribute(self, case_id: int, attribute: dict) -> None:
        self.call("POST", f"/case/{case_id}/create_misp_attribute", json=attribute)

    def create_object(self, case_id: int, name: str, template_uuid: str, attributes):
        self.call(
            "POST",
            f"/case/{case_id}/create_misp_object",
            json={
                "object-template": {"name": name, "uuid": template_uuid},
                "attributes": attributes,
            },
        )

    def add_object_attributes(self, case_id: int, object_id: int, attributes) -> None:
        self.call(
            "POST",
            f"/case/{case_id}/add_attributes/{object_id}",
            json={"attributes": attributes},
        )

    def close(self) -> None:
        self.verify.close()


# ── What an event becomes ───────────────────────────────────────────────────


def key(type_: Optional[str], value) -> str:
    return f"{type_}|{value}"


def case_title(event: dict) -> str:
    """The event's info and its uuid: Flowintel's case titles are unique,
    and two events may share an info."""
    suffix = f" [{event.get('uuid') or ''}]"
    info = str(event.get("info") or "misp-workbench event").strip()
    return info[: TITLE_LENGTH - len(suffix)] + suffix


def case_description(event: dict, workbench_url: Optional[str]) -> str:
    lines = [f"Event from misp-workbench: **{event.get('info') or ''}**", ""]
    if workbench_url:
        lines.append(f"- Event: {workbench_url.rstrip('/')}/events/{event.get('uuid')}")
    lines.append(f"- Event uuid: `{event.get('uuid')}`")
    for label, field in (
        ("Organisation", "org"),
        ("Date", "date"),
        ("Threat level", "threat_level_id"),
        ("Analysis", "analysis"),
    ):
        if event.get(field) not in (None, ""):
            lines.append(f"- {label}: {event[field]}")
    return "\n".join(lines)


def labels(event: dict) -> tuple[list[str], list[str]]:
    """The event's taxonomy tags, and its galaxy clusters by name."""
    tags, clusters = [], []
    for tag in event.get("tags") or []:
        match = _GALAXY_TAG.match(tag)
        if match:
            clusters.append(match.group(1))
        elif not tag.startswith("misp-galaxy:"):
            tags.append(tag)
    return list(dict.fromkeys(tags)), list(dict.fromkeys(clusters))


def _seen(value) -> Optional[str]:
    if value in (None, ""):
        return None
    try:
        when = (
            datetime.fromtimestamp(int(value), tz=timezone.utc)
            if str(value).isdigit()
            else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")


def without_verdicts(comment: str) -> str:
    """``comment`` with no verdict in it: only a verdict an analyst gives in
    Flowintel may come back as a sighting, not one an event's source wrote.
    Repeated, as taking one out can bring another together."""
    while True:
        cleaned = VERDICT.sub("[verdict removed]", comment)
        if cleaned == comment:
            return comment
        comment = cleaned


def attribute(record: dict, relation: Optional[str] = None) -> dict:
    """A record as a Flowintel MISP attribute."""
    payload = {
        "value": str(record.get("value")),
        "type": record.get("type"),
        "comment": without_verdicts(record.get("comment") or ""),
        "ids_flag": bool(record.get("to_ids")),
    }
    if relation is not None:
        payload["object_relation"] = relation
    for field in ("first_seen", "last_seen"):
        seen = _seen(record.get(field))
        if seen:
            payload[field] = seen
    return payload


class FlowintelTransport:
    """Cases in Flowintel: records are grouped by event, each event's go to
    its case. Records without an event, and removals, have no case to go to
    and are skipped."""

    def __init__(self, config: dict, sink_id: Optional[int] = None):
        self.config = config
        self.sink_id = sink_id
        self.client = FlowintelClient(config)

    def check(self) -> None:
        """The URL is Flowintel's and the API key is accepted."""
        self.client.call("GET", "/case/list_status")

    def send(self, records: list[dict]) -> None:
        from app.repositories import flowintel as flowintel_repository

        if self.sink_id is None:
            raise FlowintelError("a Flowintel sink sends only as itself")
        events: "OrderedDict[str, list]" = OrderedDict()
        for record in records:
            event_uuid = (record.get("event") or {}).get("uuid")
            if not event_uuid or record.get("action") == "remove":
                continue
            events.setdefault(event_uuid, []).append(record)
        for event_uuid, group in events.items():
            flowintel_repository.deliver(
                self.client, self.sink_id, self.config, event_uuid, group
            )

    def close(self) -> None:
        self.client.close()
