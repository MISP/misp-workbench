import logging
import re
from email.utils import format_datetime, parsedate_to_datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Security, status
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response, StreamingResponse
from fastapi_pagination import Page
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.auth.security import get_current_active_user
from app.auth.utils import role_has_scope
from app.db.session import get_db
from app.models import export as export_models
from app.models import user as user_models
from app.repositories import edls as edls_repository
from app.repositories import exports as exports_repository
from app.schemas import export as export_schemas
from app.schemas import user as user_schemas
from app.services import audit
from app.services.exports_storage import open_export
from app.worker import tasks

router = APIRouter()

# Content type + filename extension to serve a stored artifact under, by format.
DOWNLOAD_META = {
    "json": ("application/json", "json"),
    "csv": ("text/csv", "csv"),
    "stix": ("application/stix+json", "json"),
    "misp": ("application/json", "json"),
    "ndjson": ("application/x-ndjson", "ndjson"),
    "text": ("text/plain", "txt"),
    "cdb": ("text/plain", "cdb"),
    "suricata": ("text/plain", "rules"),
    "zeek": ("text/plain", "intel"),
    "rpz": ("text/dns", "rpz"),
}


def _validators(db_export) -> dict:
    """ETag (the artifact's sha256) and Last-Modified of a stored export."""
    headers = {"Cache-Control": "no-cache"}
    if db_export.checksum:
        headers["ETag"] = f'"{db_export.checksum}"'
    if db_export.finished_at:
        headers["Last-Modified"] = format_datetime(db_export.finished_at, usegmt=True)
    return headers


def _not_modified(request: Request, headers: dict) -> bool:
    if_none_match = request.headers.get("if-none-match")
    if if_none_match:
        tags = {t.strip() for t in if_none_match.split(",")}
        return headers.get("ETag") in tags or "*" in tags
    if_modified_since = request.headers.get("if-modified-since")
    if if_modified_since and "Last-Modified" in headers:
        try:
            return parsedate_to_datetime(headers["Last-Modified"]) <= (
                parsedate_to_datetime(if_modified_since)
            )
        except (TypeError, ValueError):
            return False
    return False


async def _open_artifact(storage_key: str):
    try:
        return await run_in_threadpool(open_export, storage_key)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error fetching export artifact",
        )


def _get_owned_export(db: Session, export_id: int, user_id: int):
    db_export = exports_repository.get_export_by_id(
        db, export_id=export_id, user_id=user_id
    )
    if not db_export:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )
    return db_export


async def get_export_params(
    filter: Optional[str] = None,
) -> export_schemas.ExportQueryParams:
    return export_schemas.ExportQueryParams(filter=filter)


@router.get("/exports/", response_model=Page[export_schemas.Export])
async def get_exports(
    db: Session = Depends(get_db),
    params: export_schemas.ExportQueryParams = Depends(get_export_params),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:read"]
    ),
):
    return exports_repository.get_exports(db, user_id=user.id, params=params)


@router.post("/exports/preview", response_model=export_schemas.ExportPreviewResult)
def preview_export(
    preview: export_schemas.ExportPreview,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:create"]
    ),
):
    """What an export with these parameters would hold, without creating it:
    how many records its query selects and the beginning of its output, in
    its format. Checked by the same rules as a new export (a 422 otherwise);
    a query OpenSearch refuses comes back as ``error``."""
    return exports_repository.preview_export(db, preview, user_id=user.id)


@router.post(
    "/exports/",
    response_model=export_schemas.Export,
    status_code=status.HTTP_201_CREATED,
)
async def create_export(
    export: export_schemas.ExportCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:create"]
    ),
):
    db_export = exports_repository.create_export(db, export=export, user_id=user.id)
    _audit(
        db,
        request,
        user,
        "export.created",
        db_export,
        **_parameters(db_export),
    )
    db.commit()
    result = tasks.run_export.delay(db_export.id)
    exports_repository.set_celery_task_id(db, db_export.id, result.id)
    db.refresh(db_export)
    return db_export


@router.post("/exports/{export_id}/run", response_model=export_schemas.Export)
async def run_export_now(
    export_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:create"]
    ),
):
    db_export = exports_repository.requeue_export(
        db, export_id=export_id, user_id=user.id
    )
    if db_export is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )
    result = tasks.run_export.delay(db_export.id)
    exports_repository.set_celery_task_id(db, db_export.id, result.id)
    db.refresh(db_export)
    return db_export


@router.get("/exports/{export_id}", response_model=export_schemas.Export)
async def get_export_by_id(
    export_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:read"]
    ),
):
    db_export = exports_repository.get_export_by_id(
        db, export_id=export_id, user_id=user.id
    )
    if not db_export:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )
    return db_export


@router.patch("/exports/{export_id}", response_model=export_schemas.Export)
async def update_export(
    export_id: int,
    payload: export_schemas.ExportUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:create"]
    ),
):
    """Rename an export or change its parameters; only the fields sent change.

    A rename keeps the stored file. Changing what the export holds (query,
    index, format, profile, options...) discards its file and, for an
    incremental export, its deltas, then re-runs it: feed consumers at an old
    cursor get a 410 and start over from the full feed. Refused with a 409
    while a run is in progress. The schedule is edited with
    PATCH /exports/{id}/schedule.
    """
    existing = exports_repository.get_export_by_id(db, export_id, user.id)
    before = _parameters(existing, with_name=True) if existing else {}
    try:
        db_export, rerun = exports_repository.update_export(
            db, export_id=export_id, user_id=user.id, payload=payload
        )
    except ValidationError as e:
        raise RequestValidationError(e.errors(include_url=False))
    except exports_repository.ExportBusy as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    if db_export is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )
    after = _parameters(db_export, with_name=True)
    changed = {
        field: {"from": before.get(field), "to": value}
        for field, value in after.items()
        if before.get(field) != value
    }
    if changed:
        _audit(
            db, request, user, "export.updated", db_export, changes=changed, rerun=rerun
        )
        db.commit()
    if rerun:
        result = tasks.run_export.delay(db_export.id)
        exports_repository.set_celery_task_id(db, db_export.id, result.id)
        db.refresh(db_export)
    return db_export


@router.patch("/exports/{export_id}/schedule", response_model=export_schemas.Export)
async def update_export_schedule(
    export_id: int,
    payload: export_schemas.ExportScheduleUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:create"]
    ),
):
    db_export = exports_repository.update_export_schedule(
        db, export_id=export_id, user_id=user.id, payload=payload
    )
    if db_export is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )
    _audit(
        db,
        request,
        user,
        "export.schedule_updated",
        db_export,
        schedule=_jsonable(db_export.schedule),
        schedule_enabled=db_export.schedule_enabled,
    )
    db.commit()
    db.refresh(db_export)
    return db_export


@router.get("/exports/{export_id}/download")
async def download_export(
    export_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:read"]
    ),
):
    db_export = _get_owned_export(db, export_id, user.id)
    if db_export.status != "completed" or not db_export.storage_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Export is not ready for download",
        )
    return await _artifact_response(request, db_export)


async def _artifact_response(request: Request, db_export) -> Response:
    """The stored artifact, or a 304 when the client's copy is current."""
    headers = _validators(db_export)
    if _not_modified(request, headers):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)

    chunks = await _open_artifact(db_export.storage_key)
    content_type, extension = DOWNLOAD_META.get(
        db_export.format, ("application/octet-stream", "dat")
    )
    filename = f"{db_export.name or f'export-{db_export.id}'}.{extension}"
    headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return StreamingResponse(chunks, media_type=content_type, headers=headers)


@router.get("/exports/{export_id}/feed")
async def get_export_feed(
    export_id: int,
    request: Request,
    since: Optional[int] = Query(
        None,
        ge=0,
        description=(
            "The X-Feed-Cursor of the last response. Omit for the full feed; "
            "with it, only the deltas written after that cursor."
        ),
    ),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:read"]
    ),
):
    """Serve an incremental export: the full artifact, or deltas since a cursor.

    Both come from storage, so polling consumers never query OpenSearch; it is
    read once per scheduled run, however many of them there are.
    """
    db_export = _get_owned_export(db, export_id, user.id)
    if not db_export.incremental:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Export is not incremental; use /download",
        )
    if db_export.cursor is None or not db_export.storage_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Export has not run yet",
        )
    return await _feed_response(request, db, db_export, since)


async def _feed_response(
    request: Request, db: Session, db_export, since: Optional[int]
) -> Response:
    """An incremental export's full artifact, or its deltas since a cursor."""
    content_type, _ = DOWNLOAD_META[db_export.format]
    cursor_header = {"X-Feed-Cursor": str(db_export.cursor)}

    if since is None:
        headers = {**_validators(db_export), **cursor_header, "X-Feed-Type": "full"}
        if _not_modified(request, headers):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        chunks = await _open_artifact(db_export.storage_key)
        return StreamingResponse(chunks, media_type=content_type, headers=headers)

    deltas = exports_repository.get_feed_deltas(db, db_export, since)
    if deltas is None:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail=(
                "since is older than the oldest retained delta; "
                "download the full feed again (omit since)"
            ),
            headers=cursor_header,
        )
    if not deltas:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=cursor_header)

    # Open every delta before responding, so a missing one is an error status
    # rather than a feed that silently stops short.
    parts = [await _open_artifact(delta.storage_key) for delta in deltas]

    def concatenated():
        try:
            for part in parts:
                yield from part
        finally:
            # Release the handles of parts not reached when a client leaves.
            for part in parts:
                part.close()

    return StreamingResponse(
        concatenated(),
        media_type=content_type,
        headers={
            **cursor_header,
            "X-Feed-Type": "delta",
            "Cache-Control": "no-cache",
        },
    )


@router.delete("/exports/{export_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_export(
    export_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["exports:delete"]
    ),
):
    db_export = _get_owned_export(db, export_id, user.id)
    # Recorded first: the row (and its id) is gone afterwards.
    _audit(db, request, user, "export.deleted", db_export, **_parameters(db_export))
    db.flush()
    result = exports_repository.delete_export(db, export_id=export_id, user_id=user.id)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export not found"
        )


# ── URL tokens ────────────────────────────────────────────────────────────

ACTOR_EXPORT_TOKEN = "export_token"
# A token reads the export, so handing one out takes reading it as well.
MANAGE_TOKENS = ["exports:read", "exports:create"]


class RedactTokens(logging.Filter):
    """Keeps export tokens out of access logs: the URL is the credential."""

    PATTERN = re.compile(r"/export/[^\s?\"/]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self.PATTERN.sub("/export/<token>", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                self.PATTERN.sub("/export/<token>", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(RedactTokens())


def _jsonable(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _parameters(db_export, with_name: bool = False) -> dict:
    """What an export holds, as its audit records give it."""
    fields = (("name",) if with_name else ()) + export_schemas.CONTENT_FIELDS
    return {field: _jsonable(getattr(db_export, field)) for field in fields}


def _audit(db, request, user, action: str, db_export, **metadata) -> None:
    audit.record(
        db,
        action=action,
        resource_type="export",
        resource_id=db_export.id,
        actor_user_id=user.id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        metadata={"name": db_export.name, **metadata},
    )


@router.get(
    "/exports/{export_id}/tokens", response_model=list[export_schemas.ExportToken]
)
def list_export_tokens(
    export_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE_TOKENS),
):
    db_export = _get_owned_export(db, export_id, user.id)
    return exports_repository.tokens_of(db, db_export)


@router.post(
    "/exports/{export_id}/tokens",
    response_model=export_schemas.ExportTokenCreated,
    status_code=status.HTTP_201_CREATED,
)
def create_export_token(
    export_id: int,
    data: export_schemas.ExportTokenCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE_TOKENS),
):
    """A token for this export only, for a security tool to fetch it with a
    plain GET at /export/{token}. Its value is in this response and nowhere
    else: only its hash is kept."""
    db_export = _get_owned_export(db, export_id, user.id)
    token, value = exports_repository.create_token(db, db_export, data, user)
    _audit(
        db,
        request,
        user,
        "export.token_created",
        db_export,
        token=token.prefix,
        allowed_ips=token.allowed_ips,
    )
    db.commit()
    db.refresh(token)
    return {
        **export_schemas.ExportToken.model_validate(token).model_dump(),
        "token": value,
        "path": f"/export/{value}",
    }


@router.delete(
    "/exports/{export_id}/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT
)
def revoke_export_token(
    export_id: int,
    token_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=MANAGE_TOKENS),
):
    """Revoke a token: the export stops answering it at once."""
    db_export = _get_owned_export(db, export_id, user.id)
    token = exports_repository.get_token(db, db_export, token_id)
    if token is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Token not found")
    exports_repository.revoke_token(token)
    _audit(db, request, user, "export.token_revoked", db_export, token=token.prefix)
    db.commit()


# ── What security tools fetch ─────────────────────────────────────────────


def _owner_refused(db: Session, db_export) -> Optional[str]:
    """Why the export's owner can't read it any more (their account was
    disabled or their role lost exports:read), or None. Exports are a
    user's own, so their tokens can't outlive the user's access."""
    owner = db.get(user_models.User, db_export.user_id)
    if owner is None or owner.disabled:
        return "owner_disabled"
    scopes = list(owner.role.scopes or []) if owner.role else []
    if not role_has_scope(scopes, "exports:read"):
        return "owner_scope"
    return None


@router.get(
    "/export/{token}",
    response_class=Response,
    responses={
        200: {
            "description": "The export's file, or for an incremental export "
            "with `since`, its changes"
        },
        304: {"description": "Unchanged since the ETag (or cursor) sent"},
        403: {"description": "The token can't be used from this address"},
        404: {"description": "No such token, or revoked or expired"},
        409: {"description": "`since` sent for an export that isn't incremental"},
        410: {"description": "`since` is out of reach: fetch the full feed again"},
        503: {"description": "The export hasn't produced a file yet"},
    },
)
async def fetch_export(
    token: str,
    request: Request,
    since: Optional[int] = Query(
        None,
        ge=0,
        description=(
            "Incremental exports only: the X-Feed-Cursor of the last response, "
            "to get only what changed since. Omit for the full file."
        ),
    ),
    db: Session = Depends(get_db),
):
    """An export's file, for security tools that can't send an Authorization
    header: the token in the URL is the only credential, and it opens this
    export alone. Served from storage as /exports/{id}/download serves it
    (ETag, 304), or as /exports/{id}/feed when the export is incremental.
    While a run replaces the file the previous one is served."""
    row = exports_repository.find_token(db, token)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    db_export = db.get(export_models.Export, row.export_id)
    # The address the connection came from: uvicorn's --forwarded-allow-ips
    # decides whether a proxy's X-Forwarded-For counts, never the client.
    ip = request.client.host if request.client else None
    # A token reads with its export owner's rights: it stops when they lose them.
    reason = edls_repository.refused(row, ip) or _owner_refused(db, db_export)

    def record(action: str, **metadata) -> None:
        audit.record(
            db,
            action=action,
            resource_type="export",
            resource_id=db_export.id,
            actor_type=ACTOR_EXPORT_TOKEN,
            actor_credential_id=row.id,
            ip_address=ip,
            user_agent=request.headers.get("user-agent"),
            metadata={"name": db_export.name, "token": row.prefix, **metadata},
        )

    if reason is not None:
        record("export.fetch_refused", reason=reason)
        db.commit()
        if reason == "address":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not from this address")
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")

    edls_repository.record_use(row, ip)
    if since is not None and not db_export.incremental:
        record("export.fetched", status=409)
        db.commit()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Export is not incremental; omit since",
        )
    if (
        not db_export.storage_key
        or not db_export.checksum
        or (db_export.incremental and db_export.cursor is None)
    ):
        record("export.fetched", status=503)
        db.commit()
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The export hasn't produced a file yet",
            headers={"Retry-After": "60"},
        )

    detail = {"since": since} if since is not None else {}
    try:
        if db_export.incremental:
            response = await _feed_response(request, db, db_export, since)
        else:
            response = await _artifact_response(request, db_export)
    except HTTPException as e:
        # A cursor out of reach (410) or a missing file: audited all the same.
        record("export.fetched", status=e.status_code, **detail)
        db.commit()
        raise
    record("export.fetched", status=response.status_code, **detail)
    db.commit()
    return response
