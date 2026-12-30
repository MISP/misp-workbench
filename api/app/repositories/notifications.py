from typing import Union
import uuid
from app.models import user as user_models
from app.models import hunt as hunt_models
from app.models import notification as notification_models
from app.models import organisation as organisation_models
from app.repositories import user_settings as user_settings_repository
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session
from fastapi_pagination.ext.sqlalchemy import paginate
from datetime import datetime, timezone
from app.services.redis import get_redis_client
from app.settings import get_settings
import json
import copy

CACHE_TTL = 60

def get_user_notifications(db: Session, user_id: int, params: dict = {}):
    query = select(notification_models.Notification)
    query = query.where(notification_models.Notification.user_id == user_id)

    if params.get("type") is not None:
        query = query.where(notification_models.Notification.type == params["type"])
    if params.get("read") is not None:
        query = query.where(notification_models.Notification.read == params["read"])
    if params.get("filter") is not None and params["filter"] != "":
        filter_value = params["filter"]
        query = query.where(
            notification_models.Notification.type.ilike(f"%{filter_value}%")
        )

    query = query.order_by(notification_models.Notification.created_at.desc())

    return paginate(db, query)


def mark_notification_as_read(
    db: Session, notification_id: Union[int, str], user_id: int
):

    if isinstance(notification_id, str) and notification_id == "all":
        notification_id = "all"

        # update all notifications for the user
        stmt = (
            update(notification_models.Notification)
            .where(notification_models.Notification.user_id == user_id)
            .values(read=True)
        )

        db.execute(stmt)
        db.commit()
    else:
        notification = db.scalars(
            select(notification_models.Notification)
            .where(
                notification_models.Notification.id == notification_id,
                notification_models.Notification.user_id == user_id,
            )
            .limit(1)
        ).first()

        if not notification:
            return None

        notification.read = True
        db.commit()
        db.refresh(notification)

    return {"status": "success"}


def unfollow_notification(db: Session, notification_id: int, user_id: int):

    notification = db.scalars(
        select(notification_models.Notification)
        .where(
            notification_models.Notification.id == notification_id,
            notification_models.Notification.user_id == user_id,
        )
        .limit(1)
    ).first()

    if not notification:
        return None

    follow_key = ""
    uuid = ""
    if notification.type.startswith("event"):
        follow_key = "events"
        uuid = notification.payload.get("event_uuid")
    elif notification.type.startswith("organisation"):
        follow_key = "organisations"
        uuid = notification.payload.get("organisation_uuid")
    elif notification.type.startswith("attribute"):
        follow_key = "attributes"
        uuid = notification.payload.get("attribute_uuid")
    elif notification.type.startswith("object"):
        follow_key = "objects"
        uuid = notification.payload.get("object_uuid")
    else:
        return {"status": "error", "message": "Unsupported notification type"}

    invalidate_follow_cache(follow_key, uuid)

    unfollow_notifications(
        db,
        follow_key=follow_key,
        uuid=uuid,
        user_id=user_id,
    )

    # delete the notification
    db.delete(notification)
    db.commit()

    return {"status": "success"}


def get_followers_for(db, follow_key: str, uuid: str):
    """
    Get all users who follow a specific organisation, event, object or attribute.

    Args:
        db: Database session.
        follow_key: 'organisations', 'events', 'objects' or 'attributes'.
        uuid: The UUID of the organisation, event, object or attribute.

    Returns:
        List of user ids.
    """

    cache_key = f"notifications:followers:{follow_key}:{uuid}"
    RedisClient = get_redis_client()
    cached = RedisClient.get(cache_key)
    if cached:
        user_ids = json.loads(cached)
    else:
        stmt = text(
            f"""
            SELECT user_id
            FROM user_settings
            WHERE namespace = 'notifications'
            AND (value -> 'follow' -> :key) @> :uuid_array
            """
        )
        result = db.execute(
            stmt,
            {
                "key": follow_key,
                "uuid_array": json.dumps([str(uuid)]),
            },
        )

        user_ids = [row.user_id for row in result]
        

        RedisClient.setex(cache_key, CACHE_TTL, json.dumps(user_ids))
    
    if not user_ids:
        return []
    
    return user_ids


def build_event_notification(
    user_id: int, type: str, event, organisation
) -> notification_models.Notification:
    return notification_models.Notification(
        user_id=user_id,
        type=type,
        entity_type="event",
        entity_uuid=event.uuid,
        read=False,
        payload={
            "event_uuid": str(event.uuid),
            "event_name": event.info,
            "organisation_uuid": str(organisation.uuid),
            "organisation_name": organisation.name,
        },
        created_at=datetime.now(),
    )


def create_event_notifications(db: Session, type: str, event):
    """Create notifications for users following the organisation or event."""

    # Get event organisation
    organisation = db.scalars(
        select(organisation_models.Organisation)
        .where(organisation_models.Organisation.id == event.orgc_id)
        .limit(1)
    ).first()

    if not organisation:
        return []

    notifications = []

    # Followers of the organisation
    org_followers = get_followers_for(db, "organisations", organisation.uuid)
    notifications += [
        build_event_notification(
            follower,
            f"organisation.event.{type}",
            event=event,
            organisation=organisation,
        )
        for follower in org_followers
    ]

    # Followers of the specific event
    event_followers = get_followers_for(db, "events", event.uuid)
    notifications += [
        build_event_notification(
            follower, f"event.{type}", event=event, organisation=organisation
        )
        for follower in event_followers
    ]

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def unfollow_notifications(db: Session, follow_key: str, uuid: str, user_id: int):
    """
    Unfollow notifications for a specific organisation or event.
    """

    user_settings = user_settings_repository.get_user_setting(
        db, user_id, "notifications"
    )
    if not user_settings:
        return {"status": "error", "message": "User settings not found"}

    followed_items = user_settings.value.get("follow", {}).get(follow_key, [])

    if uuid not in followed_items:
        return {
            "status": "error",
            "message": f"User is not following this {follow_key[:-1]}",
        }

    updated_items = [str(i) for i in followed_items if str(i) != uuid]

    updated_value = copy.deepcopy(user_settings.value)
    updated_value.setdefault("follow", {})[follow_key] = updated_items

    user_settings_repository.set_user_setting(
        db, user_id, "notifications", updated_value
    )

    return {"status": "success"}


def build_attribute_notification(
    user_id: int, type: str, attribute, event, object=None
) -> notification_models.Notification:

    payload = {
        "event_uuid": str(event.uuid),
        "event_title": event.info,
        "attribute_value": attribute.value[:10],
        "attribute_type": attribute.type,
    }

    if object:
        payload["object_uuid"] = str(object.uuid)
        payload["object_name"] = object.name

    return notification_models.Notification(
        user_id=user_id,
        type=type,
        entity_type="attribute",
        entity_uuid=attribute.uuid,
        read=False,
        payload=payload,
        created_at=datetime.now(),
    )


def create_attribute_notifications(
    db: Session, type: str, attribute
):
    """Create notifications for users following event of the attribute."""

    event = None
    event_uuid_val = getattr(attribute, "event_uuid", None)
    if event_uuid_val:
        from app.repositories import events as events_repository_local
        from uuid import UUID as _UUID
        event = events_repository_local.get_event_from_opensearch(_UUID(str(event_uuid_val)))

    if not event:
        return []

    notifications = []

    # Followers of the specific attribute
    attr_followers = get_followers_for(db, "attributes", attribute.uuid)
    notifications += [
        build_attribute_notification(
            follower,
            f"attribute.{type}",
            attribute=attribute,
            event=event,
        )
        for follower in attr_followers
    ]

    # Followers of the event
    event_followers = get_followers_for(db, "events", event.uuid)
    notifications += [
        build_attribute_notification(
            follower, f"event.attribute.{type}", attribute=attribute, event=event
        )
        for follower in event_followers
    ]

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def build_object_notification(
    user_id: int, type: str, object, event
) -> notification_models.Notification:
    return notification_models.Notification(
        user_id=user_id,
        type=type,
        entity_type="object",
        entity_uuid=object.uuid,
        read=False,
        payload={
            "event_uuid": str(event.uuid),
            "event_title": event.info,
            "object_name": object.name,
        },
        created_at=datetime.now(),
    )


def create_object_notifications(db: Session, type: str, object):
    """Create notifications for users following event of the object."""

    event = None
    event_uuid_val = getattr(object, "event_uuid", None)
    if event_uuid_val:
        from app.repositories import events as events_repository_local
        from uuid import UUID as _UUID
        event = events_repository_local.get_event_from_opensearch(_UUID(str(event_uuid_val)))

    if not event:
        return []

    notifications = []

    # Followers of the event
    event_followers = get_followers_for(db, "events", event.uuid)
    notifications += [
        build_object_notification(
            follower, f"event.object.{type}", object=object, event=event
        )
        for follower in event_followers
    ]

    # Followers of the specific object
    obj_followers = get_followers_for(db, "objects", object.uuid)
    notifications += [
        build_object_notification(
            follower,
            f"object.{type}",
            object=object,
            event=event,
        )
        for follower in obj_followers
    ]

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def create_sighting_notifications(
    db: Session, type: str, attribute: dict, sighting: dict
):
    """Create sighting notifications for users following an attribute."""
    if not attribute or not sighting:
        return []

    # Get followers of the attribute
    attribute_followers = get_followers_for(
        db, "attributes", attribute["_source"]["uuid"]
    )

    notifications = []
    for follower in attribute_followers:
        notification = notification_models.Notification(
            user_id=follower,
            type=f"attribute.sighting.{type}",
            entity_type="attribute",
            entity_uuid=attribute["_source"]["uuid"],
            read=False,
            payload={
                "sighting_value": sighting["value"],
                "sighting_type": sighting.get("type", "positive"),
                "organisation": sighting["observer"]["organisation"],
                "timestamp": sighting.get("timestamp", datetime.now().timestamp()),
                "attribute_type": attribute["_source"]["type"],
                "attribute_uuid": attribute["_source"]["uuid"],
            },
            created_at=datetime.now(),
        )
        notifications.append(notification)

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def create_sighting_notifications_bulk(
    db: Session, type: str, pairs: list[tuple[dict, dict]]
):
    """Notifications for a batch of (attribute hit, sighting) pairs, one flush.

    A SIEM reporting thousands of hits would otherwise mean a commit per
    sighting. Followers come from the per-attribute Redis cache.
    """
    notifications = []
    for attribute, sighting in pairs:
        source = attribute["_source"]
        for follower in get_followers_for(db, "attributes", source["uuid"]):
            notifications.append(
                notification_models.Notification(
                    user_id=follower,
                    type=f"attribute.sighting.{type}",
                    entity_type="attribute",
                    entity_uuid=source["uuid"],
                    read=False,
                    payload={
                        "sighting_value": sighting["value"],
                        "sighting_type": sighting.get("type", "positive"),
                        "organisation": sighting["observer"]["organisation"],
                        "timestamp": sighting.get("timestamp")
                        or datetime.now().timestamp(),
                        "attribute_type": source["type"],
                        "attribute_uuid": source["uuid"],
                    },
                    created_at=datetime.now(),
                )
            )

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def create_correlation_notifications(db: Session, type: str, correlation: dict):
    """Create correlation notifications for users following an attribute."""
    if not correlation:
        return []

    return create_correlation_notifications_bulk(db, type, [correlation])


def create_correlation_notifications_bulk(
    db: Session, type: str, correlations: list[dict]
):
    """Create the notifications for a batch of correlations in a single flush.

    Bulk correlation runs produce thousands of correlations; going through the
    single correlation path would mean a task, a session and a commit for each
    one of them.
    """
    if not correlations:
        return []

    notifications = []
    for correlation in correlations:
        # Get followers of the attribute
        attribute_followers = get_followers_for(
            db, "attributes", correlation["source_attribute_uuid"]
        )

        for follower in attribute_followers:
            notification = notification_models.Notification(
                user_id=follower,
                type=f"attribute.correlation.{type}",
                entity_type="attribute",
                entity_uuid=correlation["source_attribute_uuid"],
                read=False,
                payload={
                    "source_event_uuid": correlation["source_event_uuid"],
                    "target_event_uuid": correlation["target_event_uuid"],
                    "target_attribute_uuid": correlation["target_attribute_uuid"],
                    "target_attribute_type": correlation["target_attribute_type"],
                    "target_attribute_value": correlation["target_attribute_value"],
                },
                created_at=datetime.now(),
            )
            notifications.append(notification)

    if notifications:
        db.add_all(notifications)
        db.commit()
        _enqueue_notification_emails(db, notifications)

    return notifications


def delete_all_notifications(db: Session, user_id: int):
    db.execute(
        delete(notification_models.Notification).where(
            notification_models.Notification.user_id == user_id,
        )
    )
    db.commit()
    return {"status": "success"}


def delete_notification(db: Session, notification_id: int, user_id: int):
    notification = db.scalars(
        select(notification_models.Notification)
        .where(
            notification_models.Notification.id == notification_id,
            notification_models.Notification.user_id == user_id,
        )
        .limit(1)
    ).first()

    if not notification:
        return None

    db.delete(notification)
    db.commit()

    return {"status": "success"}


def invalidate_follow_cache(entity_type: str, entity_uuid: str):
    RedisClient = get_redis_client()
    RedisClient.delete(f"notifications:followers:{entity_type}:{entity_uuid}")


def _notification_email_subject(notification_type: str) -> str:
    prefixes = {
        "hunt.": "Hunt Results",
        "detection_profile.": "Detection Profile Changes Held",
        "attribute.sighting.": "New Sighting",
        "attribute.correlation.": "New Correlation",
        "attribute.": "Attribute Update",
        "event.attribute.": "Attribute Update",
        "event.object.": "Object Update",
        "object.": "Object Update",
        "organisation.event.": "Event Update from Followed Organisation",
        "event.": "Event Update",
    }
    for prefix, label in prefixes.items():
        if notification_type.startswith(prefix):
            return f"[misp-workbench] {label}"
    return "[misp-workbench] New Notification"


def _notification_email_body(notification: notification_models.Notification) -> str:
    lines = [f"Notification type: {notification.type}", ""]
    for key, value in (notification.payload or {}).items():
        lines.append(f"  {key}: {value}")
    return "\n".join(lines)


def _enqueue_notification_emails(
    db: Session, notifications: list[notification_models.Notification]
):
    """Dispatch a send_email task for each notification's recipient.

    Respects two controls:
    - Per-user opt-out: user_settings namespace "notifications",
      key "email_notifications" (bool, default True).
    - Global rate limit: runtime setting "notifications.email_max_per_hour"
      (int, default 10).  Tracked per-user in Redis with a 1-hour sliding
      window.  Set to 0 to disable the limit.
    """
    if not notifications:
        return
    # Lazy import to avoid circular dependency with tasks module
    from app.worker.tasks import send_email  # noqa: PLC0415
    from app.services.runtime_settings_provider import get_runtime_settings  # noqa: PLC0415

    app_settings = get_settings()
    from_addr = app_settings.Mail.from_address

    runtime = get_runtime_settings(db)
    email_max_per_hour = runtime.get_value("notifications.email_max_per_hour", default=10)

    RedisClient = get_redis_client()

    user_cache: dict[int, user_models.User] = {}
    email_enabled_cache: dict[int, bool] = {}

    for notification in notifications:
        user_id = notification.user_id

        if user_id not in user_cache:
            user = db.get(user_models.User, user_id)
            if user:
                user_cache[user_id] = user

        user = user_cache.get(user_id)
        if not user or not user.email:
            continue

        if user_id not in email_enabled_cache:
            ns = user_settings_repository.get_user_setting(db, user_id, "notifications")
            email_enabled_cache[user_id] = ns.value.get("email_notifications", True) if ns else True

        if not email_enabled_cache[user_id]:
            continue

        if email_max_per_hour > 0:
            throttle_key = f"notifications:email_throttle:{user_id}"
            count = RedisClient.incr(throttle_key)
            if count == 1:
                RedisClient.expire(throttle_key, 3600)
            if count > email_max_per_hour:
                continue

        send_email.delay(
            {
                "from": from_addr,
                "to": user.email,
                "subject": _notification_email_subject(notification.type),
                "body": _notification_email_body(notification),
            }
        )


def create_hunt_notification(
    db: Session,
    hunt: hunt_models.Hunt,
    total: int,
    prev_total: int | None,
):
    """Create a notification for the hunt owner on first run or when match count changes."""
    is_first_run = prev_total is None
    if not is_first_run and total == prev_total:
        return

    ntype = "hunt.result.first_run" if is_first_run else "hunt.result.changed"
    notification = notification_models.Notification(
        user_id=hunt.user_id,
        type=ntype,
        entity_type="hunt",
        entity_uuid=None,
        read=False,
        payload={
            "hunt_id": hunt.id,
            "hunt_name": hunt.name,
            "total": total,
            "previous_total": prev_total,
        },
        created_at=datetime.now(timezone.utc),
    )
    db.add(notification)
    db.commit()
    _enqueue_notification_emails(db, [notification])

def create_profile_held_notifications(
    db: Session, profile: dict, summary: dict, reasons: list[str]
):
    """Tell the reviewers (indicators:review) that a detection profile's
    changes wait for their approval."""
    from app.auth.utils import role_has_scope

    reviewers = [
        u
        for u in db.scalars(select(user_models.User))
        if not u.disabled
        and u.role is not None
        and role_has_scope(list(u.role.scopes or []), "indicators:review")
    ]
    notifications = [
        notification_models.Notification(
            user_id=user.id,
            type="detection_profile.changes.held",
            entity_type="detection_profile",
            entity_uuid=None,
            read=False,
            payload={
                "profile_id": profile["id"],
                "profile_name": profile["name"],
                "added": summary["added"],
                "removed": summary["removed"],
                "reasons": reasons,
            },
            created_at=datetime.now(timezone.utc),
        )
        for user in reviewers
    ]
    if not notifications:
        return []
    db.add_all(notifications)
    db.commit()
    _enqueue_notification_emails(db, notifications)
    return notifications
