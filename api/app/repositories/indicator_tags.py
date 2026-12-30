"""Tags on indicators themselves: analysts' decisions about a value.

An indicator's ``tags`` are derived: rebuilt at every sync from the tags of
its attributes and events. Local tags are the value's own, rows of
``indicator_tags`` keyed by indicator uuid like review decisions, so they
survive rebuilds and reach any source that reports the value later. The
indicator carries them as ``local_tags`` and, merged with the derived ones,
in ``tags``: profiles, hit-rate expiry, Explore and restSearch filter on
them as on any tag.

They stay local. They are never written to attributes or events, so MISP
servers and attribute-level exports never get them; indicator-level outputs
(indicator exports, detection formats, EDLs) carry the indicator's tags.
TLP is left to the sources: a TLP tag can't be a local tag.
"""

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import indicator_tag as tag_models
from app.repositories import indicators as indicators_repository
from app.services import audit
from app.services.opensearch import get_opensearch_client

logger = logging.getLogger(__name__)

MAX_BULK = 500
MAX_TAGS = 20
MAX_NAME_LENGTH = 255
QUERY_CHUNK = 1000
# Derived, never chosen: TLP comes from the sources, validation from checks.
RESERVED_PREFIXES = ("tlp:", indicators_repository.VALIDATION_TAG.split("{")[0])


class UnknownIndicators(Exception):
    def __init__(self, ids: list[str]):
        super().__init__(", ".join(ids))
        self.ids = ids


class InvalidTag(ValueError):
    pass


def indicator_ref(indicator) -> str:
    """An indicator's uuid, from its uuid or from anything with a ``type``
    and ``value``: an indicator, an attribute, an alert's attribute."""
    from uuid import UUID

    if isinstance(indicator, dict):
        if indicator.get("type") and indicator.get("value") not in (None, ""):
            return indicators_repository.indicator_uuid(
                indicator["type"], str(indicator["value"])
            )
        raise ValueError("name an indicator by its uuid, or a type and value")
    return str(UUID(str(indicator)))


def may_tag(user) -> bool:
    """Whether a user's role lets them tag indicators: for scripts and
    notebooks, which act as their owner without a token."""
    from app.auth.utils import role_has_scope

    if user is None or getattr(user, "disabled", False):
        return False
    scopes = list(getattr(getattr(user, "role", None), "scopes", None) or [])
    return role_has_scope(scopes, "indicators:tag")


def check_name(name: str) -> str:
    """The tag name, stripped; raises InvalidTag when it can't be local."""
    name = (name or "").strip()
    if not name:
        raise InvalidTag("a tag needs a name")
    if len(name) > MAX_NAME_LENGTH:
        raise InvalidTag(f"tags are at most {MAX_NAME_LENGTH} characters")
    lowered = name.lower()
    if lowered in indicators_repository.TLP_ORDER or lowered.startswith(
        RESERVED_PREFIXES
    ):
        raise InvalidTag(
            f"{name!r} can't be a local tag: TLP and validation tags come from "
            "the sources"
        )
    return name


def _rows(db: Session, ids: list[str]) -> dict[str, list[tag_models.IndicatorTag]]:
    rows: dict[str, list] = {}
    for start in range(0, len(ids), QUERY_CHUNK):
        chunk = ids[start : start + QUERY_CHUNK]
        for row in db.scalars(
            select(tag_models.IndicatorTag).where(
                tag_models.IndicatorTag.indicator_uuid.in_(chunk)
            )
        ):
            rows.setdefault(row.indicator_uuid, []).append(row)
    return rows


def tags_for(ids: Iterable[str]) -> dict[str, list[str]]:
    """The local tags of indicators, by uuid."""
    from app.database import SessionLocal

    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    with SessionLocal() as db:
        return {
            uuid: sorted(row.name for row in rows)
            for uuid, rows in _rows(db, ids).items()
        }


def change(
    db: Session,
    indicator_ids: list[str],
    add: Iterable[str] = (),
    remove: Iterable[str] = (),
    user_id: Optional[int] = None,
    request: Optional[Request] = None,
    actor_type: Optional[str] = None,
    actor_credential_id: Optional[int] = None,
    audit_metadata: Optional[dict] = None,
    audited: bool = True,
) -> dict:
    """Add and remove local tags on indicators, by uuid.

    An indicator is known by its live document or, to take a tag off one
    gone since, by its local tags. Raises InvalidTag, UnknownIndicators.
    Applied to the indicators at once; audited, one entry per indicator,
    unless the caller audits it its own way (``audited=False``).
    """
    ids = list(dict.fromkeys(indicator_ids))
    add = list(dict.fromkeys(check_name(n) for n in add))
    remove = list(dict.fromkeys((n or "").strip() for n in remove if n))
    if len(add) + len(remove) > MAX_TAGS:
        raise InvalidTag(f"at most {MAX_TAGS} tags a request")
    rows = _rows(db, ids)
    live = indicators_repository.get_indicators(ids)
    unknown = [i for i in ids if i not in live and (add or i not in rows)]
    if unknown:
        raise UnknownIndicators(unknown)

    now = datetime.now(timezone.utc)
    touched = []
    for indicator_id in ids:
        have = {row.name: row for row in rows.get(indicator_id, [])}
        known = live.get(indicator_id)
        if known is None:
            # Gone since: named by its tags, which only come off.
            row = rows[indicator_id][0]
            known = {"type": row.type, "value": row.value}
        added = [name for name in add if name not in have]
        removed = [name for name in remove if name in have]
        for name in added:
            db.add(
                tag_models.IndicatorTag(
                    indicator_uuid=indicator_id,
                    type=known["type"],
                    value=known["value"],
                    name=name,
                    user_id=user_id,
                    created_at=now,
                )
            )
        for name in removed:
            db.delete(have[name])
        if not added and not removed:
            continue
        touched.append(known["value"])
        metadata = {
            "indicator_uuid": indicator_id,
            "type": known["type"],
            "value": known["value"],
            **(audit_metadata or {}),
        }
        for verb, names in (("added", added), ("removed", removed)):
            if names and audited:
                audit.record(
                    db,
                    action=f"indicator_tag.{verb}",
                    resource_type="indicator",
                    actor_user_id=user_id,
                    actor_type=actor_type or audit.ACTOR_USER,
                    actor_credential_id=actor_credential_id,
                    request=request,
                    metadata={**metadata, "tags": names},
                )
    db.commit()
    _apply(touched)
    return {"indicators": len(touched)}


def _apply(values: list[str]) -> None:
    """Put the tags on the indicators now, so profiles and every output see
    them; the next sync goes over them again in case one raced."""
    if not values:
        return
    indicators_repository.mark_sighted(values)
    try:
        indicators_repository.refresh_values(values)
        get_opensearch_client().indices.refresh(index=indicators_repository.INDEX)
    except Exception:
        logger.exception("local tags not applied yet; the next sync will")
