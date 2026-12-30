from app.auth.utils import role_has_scope
from app.models import tag as tag_models
from app.models import user as user_models
from app.repositories import indicators as indicators_repository
from app.schemas import tag as tag_schemas
from app.services.opensearch import get_opensearch_client
from fastapi import HTTPException, Query, status
from fastapi_pagination.ext.sqlalchemy import paginate
from opensearchpy.exceptions import NotFoundError
from pymisp import MISPTag
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def get_tags(db: Session, hidden: bool = Query(None), filter: str = Query(None)):
    query = select(tag_models.Tag)

    if hidden is not None:
        query = query.where(tag_models.Tag.hide_tag == hidden)

    if filter:
        query = query.where(tag_models.Tag.name.ilike(f"%{filter}%"))

    query = query.order_by(tag_models.Tag.name)

    return paginate(db, query)


def get_tag_by_id(db: Session, tag_id: int):
    return db.scalars(
        select(tag_models.Tag).where(tag_models.Tag.id == tag_id).limit(1)
    ).first()


def get_or_create_tag_by_name(db: Session, tag_name: str) -> tag_models.Tag:
    """Look up a tag by name, creating it with sensible defaults if absent.

    Used by tagging endpoints so users can apply arbitrary new tags without a
    separate "create tag" step. The created tag is non-galaxy, exportable,
    visible, and gets a deterministic colour derived from its name.
    """
    db_tag = get_tag_by_name(db, tag_name=tag_name)
    if db_tag is not None:
        return db_tag

    return create_tag(
        db,
        tag_schemas.TagCreate(
            name=tag_name,
            colour=_default_tag_colour(tag_name),
            exportable=True,
            hide_tag=False,
            is_galaxy=False,
            is_custom_galaxy=False,
            local_only=False,
        ),
    )


def _default_tag_colour(name: str) -> str:
    """Deterministic pastel-ish hex colour from the tag name."""
    import hashlib

    digest = hashlib.md5(name.encode("utf-8")).hexdigest()
    return f"#{digest[:6]}"


def create_tag(db: Session, tag: tag_schemas.TagCreate):
    # TODO: app/Model/Tag.php::beforeValidate() && app/Model/Tag.php::$validate
    db_tag = tag_models.Tag(
        name=tag.name,
        colour=tag.colour,
        exportable=tag.exportable,
        org_id=tag.org_id,
        user_id=tag.user_id,
        hide_tag=tag.hide_tag,
        numerical_value=tag.numerical_value,
        is_galaxy=tag.is_galaxy,
        is_custom_galaxy=tag.is_custom_galaxy,
        local_only=tag.local_only,
    )

    db.add(db_tag)
    db.commit()
    db.refresh(db_tag)

    return db_tag


def update_tag(
    db: Session,
    tag_id: int,
    tag: tag_schemas.TagUpdate,
) -> tag_models.Tag:
    # TODO: app/Model/Tag.php::beforeValidate() && app/Model/Tag.php::$validate
    db_tag = get_tag_by_id(db, tag_id=tag_id)

    if db_tag is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found"
        )

    tag_patch = tag.model_dump(exclude_unset=True)
    for key, value in tag_patch.items():
        setattr(db_tag, key, value)

    db.add(db_tag)
    db.commit()
    db.refresh(db_tag)

    return db_tag


def delete_tag(db: Session, tag_id: int) -> None:
    db_tag = get_tag_by_id(db, tag_id=tag_id)

    if db_tag is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found"
        )

    db.delete(db_tag)
    db.commit()


def _tag_dict(tag: tag_models.Tag) -> dict:
    return {
        "id": tag.id,
        "name": tag.name,
        "colour": tag.colour,
        "exportable": tag.exportable,
        "hide_tag": tag.hide_tag,
        "numerical_value": tag.numerical_value,
        "is_galaxy": tag.is_galaxy,
        "is_custom_galaxy": tag.is_custom_galaxy,
        "local_only": tag.local_only,
    }


def tag_attribute(
    db: Session,
    attribute,
    tag: tag_models.Tag,
):
    client = get_opensearch_client()
    attr_uuid = str(getattr(attribute, "uuid", None))

    try:
        doc = client.get(index="misp-attributes", id=attr_uuid)
    except NotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attribute not found")

    current_tags = doc["_source"].get("tags", [])
    if any(t.get("name") == tag.name for t in current_tags):
        return current_tags

    current_tags.append(_tag_dict(tag))
    client.update(
        index="misp-attributes",
        id=attr_uuid,
        body={"doc": {"tags": current_tags}},
        refresh=True,
    )
    return current_tags


def untag_attribute(
    db: Session,
    attribute,
    tag: tag_models.Tag,
):
    client = get_opensearch_client()
    attr_uuid = str(getattr(attribute, "uuid", None))

    try:
        doc = client.get(index="misp-attributes", id=attr_uuid)
    except NotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attribute not found")

    current_tags = doc["_source"].get("tags", [])
    new_tags = [t for t in current_tags if t.get("name") != tag.name]
    if len(new_tags) == len(current_tags):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found")

    client.update(
        index="misp-attributes",
        id=attr_uuid,
        body={"doc": {"tags": new_tags}},
        refresh=True,
    )


def tag_event(
    db: Session,
    event,
    tag: tag_models.Tag,
):
    client = get_opensearch_client()
    event_uuid = str(getattr(event, "uuid", None))

    try:
        doc = client.get(index="misp-events", id=event_uuid)
    except NotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    current_tags = doc["_source"].get("tags", [])
    if any(t.get("name") == tag.name for t in current_tags):
        return current_tags

    current_tags.append(_tag_dict(tag))
    client.update(
        index="misp-events",
        id=event_uuid,
        body={"doc": {"tags": current_tags}},
        refresh=True,
    )
    indicators_repository.mark_event_changed(event_uuid)
    return current_tags


def untag_event(
    db: Session,
    event,
    tag: tag_models.Tag,
):
    client = get_opensearch_client()
    event_uuid = str(getattr(event, "uuid", None))

    try:
        doc = client.get(index="misp-events", id=event_uuid)
    except NotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    current_tags = doc["_source"].get("tags", [])
    new_tags = [t for t in current_tags if t.get("name") != tag.name]
    if len(new_tags) == len(current_tags):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tag not found")

    client.update(
        index="misp-events",
        id=event_uuid,
        body={"doc": {"tags": new_tags}},
        refresh=True,
    )
    indicators_repository.mark_event_changed(event_uuid)


def capture_tag(db: Session, tag: MISPTag, user: user_models.User) -> tag_models.Tag:
    # see: app/Model/Tag.php::captureTag

    if not role_has_scope(user.role.scopes, "*") and (
        tag.org_id != user.org_id or tag.user_id != user.id
    ):
        return False

    db_tag = get_tag_by_name(db, tag_name=tag.name)

    # TODO: handle setting MISP.incoming_tags_disabled_by_default

    if db_tag is None and role_has_scope(user.role.scopes, "tags:create"):
        db_tag = create_tag(
            db,
            tag=tag_schemas.TagCreate(
                name=tag.name,
                colour=tag.colour,
                exportable=tag.exportable,
                # Tags are shared vocabulary: whoever imports one first doesn't own it.
                org_id=None,
                user_id=None,
                hide_tag=tag.hide_tag,
                # numerical_value=tag.numerical_value, # TODO: MISPTag has no numerical_value
                is_galaxy=tag.is_galaxy,
                is_custom_galaxy=tag.is_custom_galaxy,
                local_only=tag.local_only,
            ),
        )

    if db_tag is None:
        return None

    db.add(db_tag)
    db.commit()
    db.refresh(db_tag)

    return db_tag


def get_tag_by_name(db: Session, tag_name: str):
    return db.scalars(
        select(tag_models.Tag)
        .where(func.lower(tag_models.Tag.name) == func.lower(tag_name))
        .limit(1)
    ).first()
