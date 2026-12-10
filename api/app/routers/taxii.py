"""TAXII 2.1 (beta): collections managed with taxii:* scopes, and the TAXII
server clients poll at /taxii2/ (see ``app.repositories.taxii``)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Security, status
from fastapi.responses import JSONResponse
from fastapi.security import SecurityScopes
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.security import authenticate, get_current_active_user
from app.db.session import get_db
from app.repositories import taxii as taxii_repository
from app.schemas import taxii as taxii_schemas
from app.schemas import user as user_schemas
from app.services import audit
from app.worker import tasks

router = APIRouter()

READ = ["taxii:read"]
MANAGE = ["taxii:read", "taxii:manage"]
TITLE = "misp-workbench TAXII 2.1 server (beta)"
REALM = 'Basic realm="misp-workbench TAXII", charset="UTF-8"'


# ── Collections ─────────────────────────────────────────────────────────────


def _get(db: Session, user, collection_id: int):
    try:
        return taxii_repository.get_collection(db, user, collection_id)
    except taxii_repository.CollectionNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Collection not found")


def _audit(db, request, user, action: str, collection, **metadata) -> None:
    audit.record(
        db,
        action=action,
        resource_type="taxii_collection",
        resource_id=collection.id,
        actor_user_id=user.id,
        request=request,
        metadata={"title": collection.title, **metadata},
    )


def _discovery(request: Request) -> str:
    return f"{str(request.base_url).rstrip('/')}/taxii2/"


def _api_root(request: Request) -> str:
    return f"{_discovery(request)}{taxii_repository.API_ROOT}/"


@router.get("/taxii/endpoints", response_model=taxii_schemas.Endpoints)
def get_endpoints(
    request: Request,
    user: user_schemas.User = Security(get_current_active_user, scopes=READ),
):
    """The discovery and API root URLs to give a TAXII client."""
    return {"discovery": _discovery(request), "api_root": _api_root(request)}


@router.get("/taxii/collections", response_model=list[taxii_schemas.Collection])
def list_collections(
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=READ),
):
    """Your organisation's collections (every organisation's, for admins)."""
    return taxii_repository.visible(db, user)


@router.post(
    "/taxii/collections",
    response_model=taxii_schemas.Collection,
    status_code=status.HTTP_201_CREATED,
)
def create_collection(
    data: taxii_schemas.CollectionCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE),
):
    try:
        collection = taxii_repository.create_collection(db, data, user)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Your organisation has a collection {data.title!r}",
        )
    _audit(db, request, user, "taxii_collection.created", collection)
    db.commit()
    tasks.sync_taxii_collection.delay(collection.id)
    return collection


@router.get(
    "/taxii/collections/{collection_id}", response_model=taxii_schemas.Collection
)
def get_collection(
    collection_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=READ),
):
    return _get(db, user, collection_id)


@router.patch(
    "/taxii/collections/{collection_id}", response_model=taxii_schemas.Collection
)
def update_collection(
    collection_id: int,
    data: taxii_schemas.CollectionUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE),
):
    collection = _get(db, user, collection_id)
    try:
        collection = taxii_repository.update_collection(db, collection, data)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Your organisation has a collection {data.title!r}",
        )
    _audit(
        db,
        request,
        user,
        "taxii_collection.updated",
        collection,
        fields=sorted(data.model_dump(exclude_unset=True)),
    )
    db.commit()
    if collection.enabled:
        tasks.sync_taxii_collection.delay(collection.id)
    return collection


@router.post(
    "/taxii/collections/{collection_id}/sync",
    status_code=status.HTTP_202_ACCEPTED,
)
def sync_collection(
    collection_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE),
):
    """Bring the collection in step with its profile now."""
    collection = _get(db, user, collection_id)
    tasks.sync_taxii_collection.delay(collection.id)
    return {"queued": True}


@router.delete(
    "/taxii/collections/{collection_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_collection(
    collection_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE),
):
    collection = _get(db, user, collection_id)
    _audit(db, request, user, "taxii_collection.deleted", collection)
    db.flush()
    taxii_repository.delete_collection(db, collection)


# ── TAXII 2.1 ───────────────────────────────────────────────────────────────


class TaxiiError(Exception):
    """Answered as a TAXII error message."""

    def __init__(
        self, http_status: int, title: str, description: str = "", headers=None
    ):
        self.http_status = http_status
        self.title = title
        self.description = description
        self.headers = headers or {}


def taxii_error_response(request: Request, error: TaxiiError) -> JSONResponse:
    body = {"title": error.title, "http_status": str(error.http_status)}
    if error.description:
        body["description"] = error.description
    return JSONResponse(
        body,
        status_code=error.http_status,
        media_type=taxii_repository.TAXII_MEDIA_TYPE,
        headers=error.headers,
    )


def _taxii_user(
    security_scopes: SecurityScopes, request: Request, db: Session = Depends(get_db)
):
    """The caller, from an API key (Bearer, or Basic's password) or a
    session token; errors as TAXII error messages."""
    try:
        return authenticate(security_scopes, request, db, allow_basic=True)
    except HTTPException as error:
        headers = {"WWW-Authenticate": REALM} if error.status_code == 401 else {}
        raise TaxiiError(error.status_code, str(error.detail), headers=headers)


def _accepts(request: Request) -> None:
    """406 unless the client takes TAXII 2.1 (or anything JSON)."""
    accept = request.headers.get("accept")
    if not accept:
        return
    for part in accept.split(","):
        media = part.split(";")[0].strip().lower()
        params = part.lower().replace(" ", "")
        if media in ("*/*", "application/*", "application/json"):
            return
        if media == "application/taxii+json" and (
            "version=" not in params or "version=2.1" in params
        ):
            return
    raise TaxiiError(
        status.HTTP_406_NOT_ACCEPTABLE,
        "Not acceptable",
        f"This server answers {taxii_repository.TAXII_MEDIA_TYPE}",
    )


def _respond(body: dict, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(
        body, media_type=taxii_repository.TAXII_MEDIA_TYPE, headers=headers
    )


def _root(api_root: str) -> None:
    if api_root != taxii_repository.API_ROOT:
        raise TaxiiError(status.HTTP_404_NOT_FOUND, "API root not found")


def _collection(db: Session, user, api_root: str, collection_id: str):
    _root(api_root)
    try:
        return taxii_repository.get_by_uuid(db, user, collection_id)
    except taxii_repository.CollectionNotFound:
        raise TaxiiError(status.HTTP_404_NOT_FOUND, "Collection not found")


def _collection_resource(collection) -> dict:
    resource = {
        "id": collection.uuid,
        "title": collection.title,
        "can_read": True,
        "can_write": False,
        "media_types": [taxii_repository.STIX_MEDIA_TYPE],
    }
    if collection.description:
        resource["description"] = collection.description
    return resource


def _values(request: Request, name: str) -> Optional[list[str]]:
    """A ``match[...]`` filter's values: comma separated, possibly repeated."""
    values = [
        v.strip()
        for raw in request.query_params.getlist(name)
        for v in raw.split(",")
        if v.strip()
    ]
    return values or None


def _filters(request: Request) -> dict:
    params = request.query_params
    try:
        added_after = (
            taxii_repository.parse_timestamp(params["added_after"])
            if params.get("added_after")
            else None
        )
        after = (
            taxii_repository.decode_next(params["next"]) if params.get("next") else None
        )
        limit = int(params["limit"]) if params.get("limit") else None
        versions = _values(request, "match[version]")
        if versions:
            for v in versions:
                if v not in ("last", "first", "all"):
                    taxii_repository.parse_timestamp(v)
    except (ValueError, TypeError):
        raise TaxiiError(
            status.HTTP_400_BAD_REQUEST,
            "Bad filter",
            "added_after, next, limit or match[version] isn't valid",
        )
    if limit is not None and limit < 1:
        raise TaxiiError(status.HTTP_400_BAD_REQUEST, "Bad filter", "limit < 1")
    return {
        "added_after": added_after,
        "after": after,
        "limit": limit,
        "ids": _values(request, "match[id]"),
        "types": _values(request, "match[type]"),
        "versions": versions,
        "spec_versions": _values(request, "match[spec_version]"),
    }


def _page_headers(rows: list) -> dict:
    if not rows:
        return {}
    return {
        "X-TAXII-Date-Added-First": taxii_repository.timestamp(rows[0].date_added),
        "X-TAXII-Date-Added-Last": taxii_repository.timestamp(rows[-1].date_added),
    }


def _envelope(rows: list, more: bool, objects: list) -> dict:
    body: dict = {"more": more}
    if more and rows:
        body["next"] = taxii_repository.encode_next(rows[-1].date_added)
    if objects:
        body["objects"] = objects
    return body


@router.get("/taxii2/", include_in_schema=True)
def taxii_discovery(
    request: Request,
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """TAXII 2.1 server discovery."""
    _accepts(request)
    return _respond(
        {
            "title": TITLE,
            "description": "Detection profiles' indicators, as STIX 2.1.",
            "default": _api_root(request),
            "api_roots": [_api_root(request)],
        }
    )


@router.get("/taxii2/{api_root}/")
def taxii_api_root(
    api_root: str,
    request: Request,
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """TAXII 2.1 API root information."""
    _accepts(request)
    _root(api_root)
    return _respond(
        {
            "title": TITLE,
            "versions": [taxii_repository.TAXII_MEDIA_TYPE],
            "max_content_length": 0,
        }
    )


@router.get("/taxii2/{api_root}/collections/")
def taxii_collections(
    api_root: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """The collections the caller may read."""
    _accepts(request)
    _root(api_root)
    collections = taxii_repository.visible(db, user, enabled_only=True)
    body = {}
    if collections:
        body["collections"] = [_collection_resource(c) for c in collections]
    return _respond(body)


@router.get("/taxii2/{api_root}/collections/{collection_id}/")
def taxii_collection(
    api_root: str,
    collection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    _accepts(request)
    return _respond(
        _collection_resource(_collection(db, user, api_root, collection_id))
    )


@router.get("/taxii2/{api_root}/collections/{collection_id}/manifest/")
def taxii_manifest(
    api_root: str,
    collection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """What a collection holds, without the objects themselves."""
    _accepts(request)
    collection = _collection(db, user, api_root, collection_id)
    rows, more = taxii_repository.page(db, collection, **_filters(request))
    manifest = [
        {
            "id": r.stix_id,
            "date_added": taxii_repository.timestamp(r.date_added),
            "version": r.version,
            "media_type": taxii_repository.STIX_MEDIA_TYPE,
        }
        for r in rows
    ]
    return _respond(_envelope(rows, more, manifest), _page_headers(rows))


@router.get("/taxii2/{api_root}/collections/{collection_id}/objects/")
def taxii_objects(
    api_root: str,
    collection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """A collection's objects, oldest added first; ``added_after`` and
    ``next`` page through them."""
    _accepts(request)
    collection = _collection(db, user, api_root, collection_id)
    rows, more = taxii_repository.page(db, collection, **_filters(request))
    return _respond(
        _envelope(rows, more, [r.object for r in rows]), _page_headers(rows)
    )


@router.get("/taxii2/{api_root}/collections/{collection_id}/objects/{object_id}/")
def taxii_object(
    api_root: str,
    collection_id: str,
    object_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    _accepts(request)
    collection = _collection(db, user, api_root, collection_id)
    filters = {**_filters(request), "ids": [object_id]}
    rows, more = taxii_repository.page(db, collection, **filters)
    if not rows and not filters["added_after"] and not filters["versions"]:
        raise TaxiiError(status.HTTP_404_NOT_FOUND, "Object not found")
    return _respond(
        _envelope(rows, more, [r.object for r in rows]), _page_headers(rows)
    )


@router.get(
    "/taxii2/{api_root}/collections/{collection_id}/objects/{object_id}/versions/"
)
def taxii_versions(
    api_root: str,
    collection_id: str,
    object_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """An object's versions: only the current one is kept."""
    _accepts(request)
    collection = _collection(db, user, api_root, collection_id)
    filters = {**_filters(request), "ids": [object_id], "versions": None}
    rows, _ = taxii_repository.page(db, collection, **filters)
    if not rows and not filters["added_after"]:
        raise TaxiiError(status.HTTP_404_NOT_FOUND, "Object not found")
    body: dict = {"more": False}
    if rows:
        body["versions"] = [r.version for r in rows]
    return _respond(body, _page_headers(rows))


def _read_only(db: Session, user, api_root: str, collection_id: str):
    _collection(db, user, api_root, collection_id)
    raise TaxiiError(
        status.HTTP_403_FORBIDDEN,
        "Read only",
        "This collection is filled from a detection profile",
    )


@router.post("/taxii2/{api_root}/collections/{collection_id}/objects/")
def taxii_add_objects(
    api_root: str,
    collection_id: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """Collections are read only: what they hold comes from a profile."""
    _read_only(db, user, api_root, collection_id)


@router.delete("/taxii2/{api_root}/collections/{collection_id}/objects/{object_id}/")
def taxii_delete_object(
    api_root: str,
    collection_id: str,
    object_id: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(_taxii_user, scopes=READ),
):
    """Collections are read only: what they hold comes from a profile."""
    _read_only(db, user, api_root, collection_id)
