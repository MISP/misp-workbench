import logging.config
from contextlib import asynccontextmanager

from app.routers import (
    alert_receivers,
    api_keys,
    attachments,
    attributes,
    audit_logs,
    auth,
    detection_profiles,
    diagnostics,
    edls,
    events,
    exports,
    feeds,
    galaxies,
    hunts,
    indicator_reviews,
    indicator_tags,
    indicators,
    lab,
    lookup,
    mcp,
    modules,
    object_templates,
    objects,
    organisations,
    reactor,
    roles,
    servers,
    servos,
    sinks,
    sharing_groups,
    tags,
    taxii,
    taxonomies,
    users,
    local_warninglists,
    warninglists,
    reports,
    rest_search,
    analyst_data,
    tasks,
    correlations,
    sightings,
    runtime_settings,
    user_settings,
    notifications,
)
from app.database import SessionLocal
from app.middleware import JSONServerErrorMiddleware, route_template
from app.services.tech_lab.servos import chain as servo_chain
from app.services import normalisation, outbound
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi_pagination import add_pagination
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

# setup loggers
# Import and use our custom logging setup
import sys
import os

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from setup_logging import setup_logging

setup_logging()
logger = logging.getLogger(__name__)

# MCP server (mounted as ASGI sub-app)
mcp_app = mcp.mcp.http_app(path="/")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # `setup-opensearch` creates the servo chain empty when it is missing, such
    # as on a new cluster. `api` only starts once that container has completed,
    # so syncing here puts the enabled servos in. Failing to reach OpenSearch
    # must not stop the API booting -- ingestion simply goes on without them.
    db = SessionLocal()
    try:
        servo_chain.sync_quietly(db)
    finally:
        db.close()
    # The same goes for the normalisation pipeline: the repo copy carries the
    # default rules, the stored settings may switch some off. This is also what
    # brings a new version of the script to an existing cluster.
    normalisation.sync_quietly()

    async with mcp_app.lifespan(app):
        yield


# Bootstrap application
app = FastAPI(title="misp-workbench API", version="0.1.0", lifespan=lifespan)


@app.exception_handler(outbound.DestinationRefused)
@app.exception_handler(outbound.ResponseTooLarge)
async def outbound_refused(request: Request, error: ValueError):
    """A fetch the outbound rules refused (a feed or server URL on a host that
    isn't allowed, or on a forbidden address): the caller's error, said why."""
    return JSONResponse(status_code=400, content={"detail": str(error)})


@app.exception_handler(taxii.TaxiiError)
async def taxii_error(request: Request, error: taxii.TaxiiError):
    """TAXII clients get TAXII error messages."""
    return taxii.taxii_error_response(request, error)


OPENSEARCH_UNAVAILABLE = "opensearch_unavailable"


@app.exception_handler(OpenSearchConnectionError)
async def opensearch_unavailable(request: Request, error: OpenSearchConnectionError):
    """OpenSearch can't be reached (stopped, OOM-killed, still starting, or a
    request timed out). Threat data lives there, so most reads can't be
    served: say so with a 503 the UI recognises by `code`, instead of an
    opaque 500 and a stack trace."""
    logger.error(
        "OpenSearch unavailable on %s %s: %s",
        request.method,
        route_template(request.scope),
        error,
    )
    return JSONResponse(
        status_code=503,
        content={
            "detail": "The search backend (OpenSearch) is unavailable. "
            "Threat data can't be read or written until it is back.",
            "code": OPENSEARCH_UNAVAILABLE,
        },
    )


# Unhandled errors become JSON 500s. Must stay before CORSMiddleware: the last
# one added is the outermost, and these responses need CORS headers too.
app.add_middleware(JSONServerErrorMiddleware)

# Add CORS
origins = [
    "http://localhost",
    "http://localhost:8080",
    "http://localhost:3000",
    "http://localhost:3001",
    "http://localhost:6274",
]
extra_origins = os.environ.get("CORS_ORIGINS", "")
if extra_origins:
    origins += [o.strip() for o in extra_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# OAuth2 resource
app.include_router(auth.router, tags=["OAuth2"])

# Users resource
app.include_router(users.router, tags=["Users"])

# Organisations resource
app.include_router(organisations.router, tags=["Organisations"])

# Roles resource
app.include_router(roles.router, tags=["Roles"])

# MISP-compatible restSearch. Registered before the events and attributes
# routers so `/{uuid}` routes there don't capture `restSearch`.
app.include_router(rest_search.router, tags=["restSearch"])

# Events resource
app.include_router(events.router, tags=["Events"])

# Attributes resource
app.include_router(attributes.router, tags=["Attributes"])

# Objects resource
app.include_router(objects.router, tags=["Objects"])

# Object Templates resource
app.include_router(object_templates.router, tags=["Object Templates"])

# Servers resource
app.include_router(servers.router, tags=["Servers"])

# Sharing Groups resource
app.include_router(sharing_groups.router, tags=["Sharing Groups"])

# Tags resource
app.include_router(tags.router, tags=["Tags"])

# Warninglists resource
app.include_router(warninglists.router, tags=["Warninglists"])
app.include_router(local_warninglists.router, tags=["Warninglists"])

# Taxonomies resource
app.include_router(taxonomies.router, tags=["Taxonomies"])

# Modules resource
app.include_router(modules.router, tags=["Modules"])

# Feeds resource
app.include_router(feeds.router, tags=["Feeds"])

# Galaxies resource
app.include_router(galaxies.router, tags=["Galaxies"])

# Attachments resource
app.include_router(attachments.router, tags=["Attachments"])

# Reports resource
app.include_router(reports.router, tags=["Event Reports"])
app.include_router(analyst_data.router, tags=["Analyst Data"])

# Tasks resource
app.include_router(tasks.router, tags=["Tasks"])

# Correlations resource
app.include_router(correlations.router, tags=["Correlations"])

# Sightings resource
app.include_router(sightings.router, tags=["Sightings"])

# Runtime Settings resource
app.include_router(runtime_settings.router, tags=["Runtime Settings"])

# User Settings resource
app.include_router(user_settings.router, tags=["User Settings"])

# Diagnostics resource
app.include_router(diagnostics.router, tags=["Diagnostics"])

# Hunts resource
app.include_router(hunts.router, tags=["Hunts"])

# Bulk indicator lookup
app.include_router(lookup.router, tags=["Lookup"])

# Detection profiles shared by all outputs
app.include_router(detection_profiles.router, tags=["Detection profiles"])

# Consolidated indicators (one per type + value). The review queue first:
# /indicators/review would otherwise be read as an indicator uuid.
app.include_router(indicator_reviews.router, tags=["Indicators"])
app.include_router(indicator_tags.router, tags=["Indicators"])
app.include_router(indicators.router, tags=["Indicators"])

# Exports resource
app.include_router(exports.router, tags=["Exports"])

# External dynamic lists, and what firewalls fetch
app.include_router(edls.router, tags=["External dynamic lists"])

# TAXII 2.1 collections (beta), and the TAXII server clients poll
app.include_router(taxii.router, tags=["TAXII"])

# Inbound alert webhooks, and what SIEMs post
app.include_router(alert_receivers.router, tags=["Alert receivers"])

# Outbound sinks resource
app.include_router(sinks.router, tags=["Sinks"])

# Notifications resource
app.include_router(notifications.router, tags=["Notifications"])

# API Keys resource
app.include_router(api_keys.router, tags=["API Keys"])

# Audit Logs resource
app.include_router(audit_logs.router, tags=["Audit Logs"])

# Tech Lab — Reactor Scripts
app.include_router(reactor.router, tags=["Tech Lab / Reactor"])

# Tech Lab — Notebooks
app.include_router(lab.router, tags=["Tech Lab / Notebooks"])

# Tech Lab — Transformation Servos
app.include_router(servos.router, tags=["Tech Lab / Servos"])

# MCP config endpoint (must be registered before the /mcp mount)
app.include_router(mcp.router, tags=["MCP"])

# MCP server (Streamable HTTP at /mcp)
app.mount("/mcp", mcp_app)

add_pagination(app)
