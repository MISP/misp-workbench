"""TAXII 2.1 collections (beta): a detection profile's indicators, as STIX.

A collection is kept in step with its profile by a periodic sync, like a
membership-synced sink (see ``profile_membership``), into ``taxii_objects``;
clients poll that table, never OpenSearch.

- An indicator that joins the profile becomes STIX indicators (one per value
  it holds: a ``domain|ip`` gives two), with its score as ``confidence``,
  ``valid_until`` some days after it was last seen, its tags as labels, its
  TLP as a marking, and ``created_by_ref`` the organisation reporting it
  most.
- One whose content changed (score, tags, last seen) gets a new version.
- One that leaves gets a new version that has expired (``valid_until``
  now). Not revoked: revoking is final in STIX, and the value may come back.

Only the current version of an object is kept. Each version carries a
``date_added`` distinct within its collection, which also serves as its
``modified``: polling by ``added_after`` or ``next`` never skips one.
"""

import base64
import logging
import uuid as uuid_module
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.models import taxii as taxii_models
from app.schemas import taxii as taxii_schemas

logger = logging.getLogger(__name__)

API_ROOT = "api"
TAXII_MEDIA_TYPE = "application/taxii+json;version=2.1"
STIX_MEDIA_TYPE = "application/stix+json;version=2.1"
# Objects in one response, when the client asks for none or more.
DEFAULT_LIMIT = 500
MAX_LIMIT = 1000
# Expired objects are served this long, then dropped.
EXPIRED_RETENTION_DAYS = 90
SYNC_LOCK_SECONDS = 30 * 60
REFRESH_LOCK = "taxii:refresh"
# STIX ids of a collection's objects: the same from one sync to the next.
OBJECT_NAMESPACE = uuid_module.UUID("8a1f6c2e-0d4b-4f7e-9b35-2c6a8e1d4f90")
# Kept as each object's version, unchanged when its content is.
VOLATILE = ("modified", "created")


class CollectionNotFound(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def timestamp(value: datetime) -> str:
    """A STIX / TAXII timestamp, to the microsecond."""
    return _aware(value).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_timestamp(value: str) -> datetime:
    """A STIX / TAXII timestamp (any precision, ``Z`` or an offset)."""
    text = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
    # Python takes at most six fractional digits.
    if "." in text:
        head, rest = text.split(".", 1)
        digits = "".join(c for c in rest if c.isdigit())
        tail = rest[len(digits) :]
        text = f"{head}.{(digits + '000000')[:6]}{tail}"
    parsed = datetime.fromisoformat(text)
    return _aware(parsed)


# ── Collections ─────────────────────────────────────────────────────────────


def sees_all(user) -> bool:
    """Admins see and manage every organisation's collections."""
    return "*" in list(getattr(getattr(user, "role", None), "scopes", None) or [])


def visible(db: Session, user, enabled_only: bool = False) -> list:
    query = select(taxii_models.TaxiiCollection)
    if not sees_all(user):
        query = query.where(taxii_models.TaxiiCollection.org_id == user.org_id)
    if enabled_only:
        query = query.where(taxii_models.TaxiiCollection.enabled.is_(True))
    return db.scalars(query.order_by(taxii_models.TaxiiCollection.title)).all()


def get_collection(db: Session, user, collection_id: int):
    collection = db.get(taxii_models.TaxiiCollection, collection_id)
    if collection is None or not (sees_all(user) or collection.org_id == user.org_id):
        raise CollectionNotFound(collection_id)
    return collection


def get_by_uuid(db: Session, user, collection_uuid: str):
    """An enabled collection the user may poll."""
    collection = db.scalars(
        select(taxii_models.TaxiiCollection).where(
            taxii_models.TaxiiCollection.uuid == collection_uuid,
            taxii_models.TaxiiCollection.enabled.is_(True),
        )
    ).one_or_none()
    if collection is None or not (sees_all(user) or collection.org_id == user.org_id):
        raise CollectionNotFound(collection_uuid)
    return collection


def using_profile(db: Session, profile_id: int) -> list:
    return db.scalars(
        select(taxii_models.TaxiiCollection)
        .where(taxii_models.TaxiiCollection.profile_id == profile_id)
        .order_by(taxii_models.TaxiiCollection.title)
    ).all()


def _check_profile(db: Session, profile_id: int) -> None:
    from app.repositories import detection_profiles

    if detection_profiles.get_profile(db, profile_id) is None:
        raise ValueError(f"No detection profile {profile_id}")


def create_collection(db: Session, data: taxii_schemas.CollectionCreate, user):
    _check_profile(db, data.profile_id)
    collection = taxii_models.TaxiiCollection(
        **data.model_dump(),
        uuid=str(uuid_module.uuid4()),
        org_id=user.org_id,
        created_by=user.id,
        created_at=_now(),
    )
    db.add(collection)
    db.commit()
    db.refresh(collection)
    return collection


# A change to these makes every member worth another look.
_RESHAPING = ("profile_id", "valid_days")


def update_collection(db: Session, collection, data: taxii_schemas.CollectionUpdate):
    patch = data.model_dump(exclude_unset=True)
    for key in ("title", "profile_id", "valid_days", "refresh_minutes", "enabled"):
        if key in patch and patch[key] is None:
            raise ValueError(f"{key} can't be empty")
    if "profile_id" in patch:
        _check_profile(db, patch["profile_id"])
    reshaped = any(
        key in patch and patch[key] != getattr(collection, key) for key in _RESHAPING
    )
    for key, value in patch.items():
        setattr(collection, key, value)
    if reshaped:
        collection.changes_since = None
        # Due now.
        collection.synced_at = None
    collection.updated_at = _now()
    db.commit()
    db.refresh(collection)
    return collection


def delete_collection(db: Session, collection) -> None:
    """Its objects go with it."""
    db.delete(collection)
    db.commit()


def due(db: Session, now: Optional[datetime] = None) -> list:
    now = now or _now()
    return [
        c
        for c in db.scalars(
            select(taxii_models.TaxiiCollection).where(
                taxii_models.TaxiiCollection.enabled.is_(True)
            )
        )
        if c.synced_at is None
        or _aware(c.synced_at) + timedelta(minutes=c.refresh_minutes) <= now
    ]


def refresh_due(db: Session) -> int:
    """Sync the collections due, one run at a time."""
    from app.services.redis import get_redis_client

    redis = get_redis_client()
    if not redis.set(REFRESH_LOCK, "1", nx=True, ex=3600):
        return 0
    try:
        synced = 0
        for collection in due(db):
            sync(db, collection)
            synced += 1
        return synced
    finally:
        redis.delete(REFRESH_LOCK)


# ── STIX ────────────────────────────────────────────────────────────────────


def _object_id(kind: str, *parts: str) -> str:
    return f"{kind}--{uuid_module.uuid5(OBJECT_NAMESPACE, '|'.join(parts))}"


def identity(name: str) -> dict:
    """The organisation an indicator is reported by most, as a STIX identity."""
    return {
        "type": "identity",
        "spec_version": "2.1",
        "id": _object_id("identity", "organisation", name),
        "name": name[:250],
        "identity_class": "organization",
    }


def stix_objects(indicator: dict, valid_days: int, now: datetime) -> list[dict]:
    """The STIX objects a consolidated indicator becomes: its indicators,
    and the identity they're created by. ``created`` and ``modified`` are
    set when stored."""
    from app.services.sinks import formatters, vendors

    record = formatters.indicator_record(indicator)
    organisations = indicator.get("organisations") or []
    creator = (
        identity(str(organisations[0]["name"]))
        if organisations and organisations[0].get("name")
        else None
    )
    valid_until = vendors._time(_valid_until(record, valid_days, now))
    objects = []
    # One per observable, in the same order.
    for (kind, value), stix in zip(
        vendors.observables(record),
        vendors.stix_indicators(record, {"valid_days": valid_days}, now),
    ):
        # Per indicator: an ip-src and an ip-dst with the same address are
        # two members, and leave the profile apart.
        stix["id"] = _object_id("indicator", indicator["uuid"], kind, value)
        stix["name"] = value[:250]
        if "valid_until" in stix:
            stix["valid_until"] = valid_until
        stix.pop("modified", None)
        stix.pop("created", None)
        if creator is not None:
            stix["created_by_ref"] = creator["id"]
        objects.append(stix)
    if objects and creator is not None:
        objects.append(creator)
    return objects


def _valid_until(record: dict, valid_days: int, now: datetime) -> datetime:
    """``valid_days`` after the value was last seen; for one nobody has seen
    for longer, the end of the next day (UTC). Rounded to the day so that
    looking at it again the same day finds nothing changed, rather than a
    new version every sync."""
    from app.services.sinks import vendors

    seen = vendors.last_seen(record) or now
    floor = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) + timedelta(days=1)
    return max(seen + timedelta(days=valid_days), floor)


def _content(stix: dict) -> dict:
    return {k: v for k, v in stix.items() if k not in VOLATILE}


# ── Sync ────────────────────────────────────────────────────────────────────


def _owner(collection_id: int) -> str:
    return f"taxii:{collection_id}"


class _Writer:
    """Stores new versions of a collection's objects, each with a
    ``date_added`` after every other in the collection."""

    def __init__(self, db: Session, collection, now: datetime):
        self.db = db
        self.collection = collection
        self.now = now
        latest = db.scalar(
            select(func.max(taxii_models.TaxiiObject.date_added)).where(
                taxii_models.TaxiiObject.collection_id == collection.id
            )
        )
        self.clock = (
            max(now, _aware(latest) + timedelta(microseconds=1)) if latest else now
        )
        self.written = 0

    def _tick(self) -> datetime:
        added = self.clock
        self.clock += timedelta(microseconds=1)
        return added

    def _rows(self, column, values: Iterable) -> list:
        values = list(values)
        if not values:
            return []
        return self.db.scalars(
            select(taxii_models.TaxiiObject).where(
                taxii_models.TaxiiObject.collection_id == self.collection.id,
                column.in_(values),
            )
        ).all()

    def _store(self, row, stix: dict, indicator_uuid: Optional[str], active: bool):
        added = self._tick()
        version = timestamp(added)
        created = (row.object or {}).get("created") if row is not None else None
        stix = {**stix, "created": created or version, "modified": version}
        if row is None:
            row = taxii_models.TaxiiObject(
                collection_id=self.collection.id, stix_id=stix["id"]
            )
            self.db.add(row)
        row.stix_type = stix["type"]
        row.version = version
        row.date_added = added
        row.indicator_uuid = indicator_uuid
        row.active = active
        row.object = stix
        self.written += 1

    def upsert(self, indicators: list[dict]) -> None:
        """Add members, or a new version of those whose content changed."""
        wanted = []
        for indicator in indicators:
            for stix in stix_objects(indicator, self.collection.valid_days, self.now):
                owner = None if stix["type"] == "identity" else indicator["uuid"]
                wanted.append((stix, owner))
        rows = {
            r.stix_id: r
            for r in self._rows(
                taxii_models.TaxiiObject.stix_id, {s["id"] for s, _ in wanted}
            )
        }
        done = set()
        for stix, owner in wanted:
            if stix["id"] in done:
                continue
            done.add(stix["id"])
            row = rows.get(stix["id"])
            if row is not None and row.active and _content(row.object) == stix:
                continue
            if row is not None and owner is None:
                # An identity: written once.
                continue
            self._store(row, stix, owner, active=True)

    def expire(self, indicator_uuids: list[str], reasons: dict) -> None:
        """A new version of the objects of indicators that left: expired."""
        for row in self._rows(taxii_models.TaxiiObject.indicator_uuid, indicator_uuids):
            if not row.active:
                continue
            stix = dict(row.object)
            valid_from = parse_timestamp(stix["valid_from"])
            if valid_from >= self.now:
                stix["valid_from"] = timestamp(self.now - timedelta(minutes=1))
            stix["valid_until"] = timestamp(self.now)
            stix["description"] = (
                f"Removed: {reasons.get(row.indicator_uuid) or 'left the collection'}"
            )
            self._store(row, stix, row.indicator_uuid, active=False)


def _previous(db: Session, collection) -> str:
    """The collection's members (indicators with an active object), as a
    temporary Redis set: what the next diff is taken against."""
    from app.repositories import profile_membership
    from app.services.redis import get_redis_client

    redis = get_redis_client()
    key = f"{profile_membership.KEY_PREFIX}:tmp:{uuid_module.uuid4().hex}:previous"
    redis.sadd(key, profile_membership.SENTINEL)
    batch = []
    query = (
        select(taxii_models.TaxiiObject.indicator_uuid)
        .where(
            taxii_models.TaxiiObject.collection_id == collection.id,
            taxii_models.TaxiiObject.active.is_(True),
            taxii_models.TaxiiObject.indicator_uuid.isnot(None),
        )
        .distinct()
    )
    for (indicator_uuid,) in db.execute(
        query.execution_options(yield_per=profile_membership.CHUNK)
    ):
        batch.append(indicator_uuid)
        if len(batch) >= profile_membership.CHUNK:
            redis.sadd(key, *batch)
            batch = []
    if batch:
        redis.sadd(key, *batch)
    redis.expire(key, 6 * 3600)
    return key


def sync(db: Session, collection) -> None:
    """Bring a collection in step with its profile. A failure is recorded
    on it; the objects already there keep being served."""
    from app.services.redis import get_redis_client

    redis = get_redis_client()
    lock = f"{_owner(collection.id)}:lock"
    if not redis.set(lock, "1", nx=True, ex=SYNC_LOCK_SECONDS):
        return
    collection_id = collection.id
    try:
        _sync(db, collection)
        collection.sync_error = None
    except Exception as error:
        logger.exception("TAXII collection %s failed to sync", collection_id)
        db.rollback()
        collection = db.get(taxii_models.TaxiiCollection, collection_id)
        if collection is None:
            return
        collection.sync_error = str(error) or error.__class__.__name__
    finally:
        redis.delete(lock)
    collection.synced_at = _now()
    db.commit()


def _sync(db: Session, collection) -> None:
    from app.repositories import detection_profiles, profile_gate, profile_membership
    from app.repositories import sinks as sinks_repository
    from app.services.redis import get_redis_client

    started = _now()
    profile = detection_profiles.load(collection.profile_id)
    # A run of the profile: release its changes, less what its approval gate
    # holds; only released members are served.
    profile_gate.ready(profile["id"])
    rules = profile["rules"]
    ctx = detection_profiles.context()

    previous = _previous(db, collection)
    diff = profile_membership.Diff(_owner(collection.id), rules, ctx, previous)
    try:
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
        writer = _Writer(db, collection, started)
        for removals in diff.removals():
            writer.expire(
                [r["uuid"] for r in removals],
                {r["uuid"]: r.get("reason") for r in removals},
            )
        for added in diff.added_indicators():
            writer.upsert(sinks_repository.exclusions_hold(rules, added, diff))
        for changed in diff.changed_indicators(collection.changes_since or 0):
            writer.upsert(changed)
        members = diff.members
    finally:
        diff.discard()
        get_redis_client().delete(previous)

    db.execute(
        delete(taxii_models.TaxiiObject)
        .where(
            taxii_models.TaxiiObject.collection_id == collection.id,
            taxii_models.TaxiiObject.active.is_(False),
            taxii_models.TaxiiObject.date_added
            < started - timedelta(days=EXPIRED_RETENTION_DAYS),
        )
        .execution_options(synchronize_session=False)
    )
    db.flush()
    collection.member_count = members
    collection.object_count = db.scalar(
        select(func.count(taxii_models.TaxiiObject.id)).where(
            taxii_models.TaxiiObject.collection_id == collection.id
        )
    )
    # Written while this ran: looked at again next time.
    collection.changes_since = int(started.timestamp()) - 1
    if writer.written:
        logger.info(
            "TAXII collection %s: %s new versions, %s members",
            collection.id,
            writer.written,
            members,
        )


# ── Polling ─────────────────────────────────────────────────────────────────


def encode_next(added: datetime) -> str:
    return base64.urlsafe_b64encode(timestamp(added).encode()).decode().rstrip("=")


def decode_next(token: str) -> datetime:
    padded = token + "=" * (-len(token) % 4)
    return parse_timestamp(base64.urlsafe_b64decode(padded.encode()).decode())


def page(
    db: Session,
    collection,
    *,
    added_after: Optional[datetime] = None,
    after: Optional[datetime] = None,
    limit: Optional[int] = None,
    ids: Optional[list[str]] = None,
    types: Optional[list[str]] = None,
    versions: Optional[list[str]] = None,
    spec_versions: Optional[list[str]] = None,
) -> tuple[list, bool]:
    """A page of a collection's objects, oldest added first, and whether
    more follow. ``after`` is where the previous page ended (``next``).

    Only an object's current version is kept, so ``match[version]`` of
    ``last``, ``first`` and ``all`` all give it; a timestamp gives it when
    it is that version.
    """
    limit = min(limit or DEFAULT_LIMIT, MAX_LIMIT)
    if spec_versions and "2.1" not in spec_versions:
        return [], False
    query = select(taxii_models.TaxiiObject).where(
        taxii_models.TaxiiObject.collection_id == collection.id
    )
    for bound in (added_after, after):
        if bound is not None:
            query = query.where(taxii_models.TaxiiObject.date_added > bound)
    if ids:
        query = query.where(taxii_models.TaxiiObject.stix_id.in_(ids))
    if types:
        query = query.where(taxii_models.TaxiiObject.stix_type.in_(types))
    if versions:
        named = {"last", "first", "all"}
        stamps = [v for v in versions if v not in named]
        if stamps and not set(versions) & named:
            query = query.where(
                taxii_models.TaxiiObject.version.in_(
                    [timestamp(parse_timestamp(v)) for v in stamps]
                )
            )
    rows = db.scalars(
        query.order_by(taxii_models.TaxiiObject.date_added).limit(limit + 1)
    ).all()
    return rows[:limit], len(rows) > limit
