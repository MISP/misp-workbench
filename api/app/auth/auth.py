import random
import string
from datetime import datetime, timedelta, timezone
from typing import Union
from uuid import uuid4

import bcrypt
import jwt
from app.db.session import get_db
from app.repositories import users as users_repository
from app.schemas import user as user_schemas
from app.settings import Settings, get_settings
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.services.redis import get_redis_client


class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str


class TokenData(BaseModel):
    username: str = ""
    scopes: list[str] = []


AVAILABLE_SCOPES: dict[str, str] = {
        "users:me": "Read information about the current user.",
        "users:create": "Create users.",
        "users:read": "Read users.",
        "users:update": "Update users.",
        "users:delete": "Delete users.",
        "organisations:create": "Create organisations.",
        "organisations:read": "Read organisations.",
        "organisations:update": "Update organisations.",
        "organisations:delete": "Delete organisations.",
        "roles:create": "Create roles.",
        "roles:read": "Read roles.",
        "roles:update": "Update roles.",
        "roles:delete": "Delete roles.",
        "events:create": "Create events.",
        "events:read": "Read events.",
        "events:update": "Update events.",
        "events:delete": "Delete events.",
        "events:tag": "Tag events.",
        "events:publish": "Publish events.",
        "attributes:create": "Create attributes.",
        "attributes:read": "Read attributes.",
        "attributes:update": "Update attributes.",
        "attributes:delete": "Delete attributes.",
        "attributes:tag": "Tag attributes.",
        "objects:create": "Create objects.",
        "objects:read": "Read objects.",
        "objects:update": "Update objects.",
        "objects:delete": "Delete objects.",
        "servers:create": "Create servers.",
        "servers:read": "Read servers.",
        "servers:update": "Update servers.",
        "servers:delete": "Delete servers.",
        "servers:pull": "Pull server by id.",
        "servers:push": "Push server by id.",
        "servers:test": "Test server connection by id.",
        "servers:events_index": "Index server events by id.",
        "sharing_groups:create": "Create sharing groups.",
        "sharing_groups:read": "Read sharing groups.",
        "sharing_groups:update": "Update sharing groups.",
        "sharing_groups:delete": "Delete sharing groups.",
        "tags:create": "Create tags.",
        "tags:read": "Read tags.",
        "tags:update": "Update tags.",
        "tags:delete": "Delete tags.",
        "taxonomies:create": "Create taxonomies.",
        "taxonomies:read": "Read taxonomies.",
        "taxonomies:update": "Update taxonomies.",
        "taxonomies:delete": "Delete taxonomies.",
        "warninglists:read": "Read warninglists and check values against them.",
        "warninglists:update": "Enable or disable warninglists and update them.",
        "local_warninglists:manage": "Manage the organisation's own warninglists and their entries.",
        "modules:read": "Read misp-modules.",
        "modules:update": "Update misp-modules.",
        "modules:query": "Query misp-modules.",
        "feeds:create": "Create feeds.",
        "feeds:read": "Read feeds.",
        "feeds:update": "Update feeds.",
        "feeds:delete": "Delete feeds.",
        "feeds:fetch": "Fetch feeds.",
        "feeds:test": "Test feed connection by id.",
        "galaxies:create": "Create galaxies.",
        "galaxies:read": "Read galaxies.",
        "galaxies:update": "Update galaxies.",
        "galaxies:delete": "Delete galaxies.",
        "attachments:download": "Download attachments.",
        "attachments:upload": "Upload attachments.",
        "attachments:delete": "Delete attachments.",
        "tasks:read": "Read tasks.",
        "tasks:delete": "Delete tasks.",
        "workers:update": "Update workers.",
        "correlations:read": "Read correlations.",
        "correlations:create": "Create correlations.",
        "correlations:delete": "Delete correlations.",
        "analyst_data:read": "Read analyst data (notes, opinions, relationships).",
        "analyst_data:create": "Create analyst data (notes, opinions, relationships).",
        "analyst_data:update": "Update analyst data (notes, opinions, relationships).",
        "analyst_data:delete": "Delete analyst data (notes, opinions, relationships).",
        "reports:read": "Read reports.",
        "reports:create": "Create reports.",
        "reports:update": "Update reports.",
        "reports:tag": "Tag reports.",
        "reports:delete": "Delete reports.",
        "sightings:create": "Create sightings.",
        "sightings:read": "Read sightings.",
        "sightings:update": "Update sightings.",
        "sightings:delete": "Delete sightings.",
        "settings:create": "Create settings.",
        "settings:read": "Read settings.",
        "settings:update": "Update settings.",
        "settings:delete": "Delete settings.",
        "hunts:create": "Create hunts.",
        "hunts:read": "Read hunts.",
        "hunts:update": "Update hunts.",
        "hunts:delete": "Delete hunts.",
        "hunts:run": "Run hunts.",
        "exports:create": "Create IOC exports.",
        "exports:read": "Read and download IOC exports.",
        "exports:delete": "Delete IOC exports.",
        "edls:read": "Read the organisation's external dynamic lists (EDLs).",
        "edls:manage": "Manage the organisation's external dynamic lists and their URL tokens.",
        "taxii:read": "Read the organisation's TAXII 2.1 collections and poll their objects.",
        "taxii:manage": "Manage the organisation's TAXII 2.1 collections.",
        "alert_receivers:read": "Read the organisation's inbound alert webhooks.",
        "alert_receivers:manage": "Manage the organisation's inbound alert webhooks, their mappings and tokens.",
        "detection_profiles:read": "Read detection profiles and preview what they select.",
        "detection_profiles:create": "Create detection profiles.",
        "detection_profiles:update": "Update detection profiles.",
        "detection_profiles:delete": "Delete detection profiles.",
        "indicators:review": "Approve, reject or snooze indicators in the review queue.",
        "indicators:tag": "Tag indicators themselves: tags on the value, kept through rebuilds.",
        "sinks:read": "Read outbound sinks and their delivery status.",
        "sinks:create": "Create outbound sinks.",
        "sinks:update": "Update outbound sinks.",
        "sinks:delete": "Delete outbound sinks.",
        "sinks:test": "Send test messages and replay events to outbound sinks.",
        "sinks:send": "Send to outbound sinks from notebooks and reactor scripts (without seeing their configuration).",
        "reactor:create": "Create Tech Lab reactor scripts.",
        "reactor:read": "Read Tech Lab reactor scripts and runs.",
        "reactor:update": "Update Tech Lab reactor scripts.",
        "reactor:delete": "Delete Tech Lab reactor scripts.",
        "reactor:run": "Run a Tech Lab reactor script test execution.",
        "lab:create": "Create Tech Lab notebooks and folders.",
        "lab:read": "Read Tech Lab notebooks, folders, and executions.",
        "lab:update": "Update Tech Lab notebooks and folders.",
        "lab:delete": "Delete Tech Lab notebooks and folders.",
        "lab:run": "Execute cells in a Tech Lab notebook.",
        "servos:read": "Read Tech Lab transformation servos and ingest pipelines.",
        "servos:create": "Create Tech Lab transformation servos.",
        "servos:update": "Update Tech Lab transformation servos.",
        "servos:delete": "Delete Tech Lab transformation servos.",
        "servos:run": "Re-apply Tech Lab servos to attributes already indexed.",
        "notifications:read": "Read notifications.",
        "notifications:update": "Update notifications.",
        "user_settings:read": "Read user settings.",
        "user_settings:update": "Update user settings.",
        "api_keys:read": "Read own API keys.",
        "api_keys:create": "Create own API keys.",
        "api_keys:update": "Update own API keys.",
        "api_keys:delete": "Delete own API keys.",
        "api_keys:admin": "Manage API keys of any user.",
        "audit_logs:admin": "Read the system audit log.",
        "mcp:list_tools": "List MCP tools.",
        "mcp:list_resources": "List MCP resources.",
        "mcp:list_prompts": "List MCP prompts.",
        "mcp:search_events": "Search events via MCP.",
        "mcp:search_attributes": "Search attributes via MCP.",
        "mcp:get_event": "Get event details via MCP.",
        "mcp:get_correlations": "Get correlations via MCP.",
        "mcp:detect_indicator_type": "Detect indicator types via MCP.",
        "mcp:get_statistics": "Get statistics via MCP.",
        "mcp:get_tags": "List tags via MCP.",
        "mcp:get_index_mapping": "Get index mappings via MCP.",
        "mcp:search_galaxy": "Search galaxy clusters via MCP.",
        "mcp:search_taxonomy": "Search taxonomies via MCP.",
        "mcp:get_sightings": "Get sightings via MCP.",
        "mcp:list_hunts": "List hunts via MCP.",
        "mcp:get_hunt_results": "Get hunt results via MCP.",
        "mcp:run_hunt": "Run hunts via MCP.",
        "mcp:config": "Generate an MCP client configuration token.",
        "mcp:get_event_reports": "Get event reports via MCP.",
        "mcp:search_event_reports": "Search event reports via MCP.",
        "mcp:create_event_report": "Create event reports via MCP.",
        "mcp:get_notifications": "Get user notifications via MCP.",
        "mcp:list_modules": "List enrichment modules via MCP.",
}

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="auth/token",
    scopes=AVAILABLE_SCOPES,
)


def verify_password(plain_password, hashed_password):
    return bcrypt.checkpw(plain_password.encode(), hashed_password.encode())


def get_password_hash(password):
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def create_access_token(
    data: dict,
    expires_delta: Union[timedelta, None] = None,
    settings: Settings = get_settings(),
):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=15)
    to_encode.update({"exp": expire, "jti": str(uuid4())})
    encoded_jwt = jwt.encode(
        to_encode, settings.OAuth2.secret_key, algorithm=settings.OAuth2.algorithm
    )
    return encoded_jwt


def create_refresh_token(
    data: dict,
    expires_delta: Union[timedelta, None] = None,
    settings: Settings = get_settings(),
):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(days=7)
    to_encode.update({"exp": expire, "jti": str(uuid4())})
    encoded_jwt = jwt.encode(
        to_encode,
        settings.OAuth2.refresh_secret_key,
        algorithm=settings.OAuth2.algorithm,
    )
    return encoded_jwt


def is_token_revoked(decrypted_token):
    jti = decrypted_token["jti"]

    RedisClient = get_redis_client()
    cache_key = f"auth:jwt_denylist:{jti}"
    revoked = RedisClient.get(cache_key)

    return revoked is not None


def add_token_to_denylist(jti: str):
    RedisClient = get_redis_client()
    cache_key = f"auth:jwt_denylist:{jti}"
    RedisClient.set(cache_key, "revoked")


def authenticate_user(db: Session, username: str, password: str):
    user = users_repository.get_user_by_email(db, username)
    if not user:
        return False
    if not verify_password(password, user.hashed_password):
        return False
    return user


def get_scopes_for_user(user: user_schemas.User) -> list[str]:
    return list(user.role.scopes)


def get_random_password():
    return "".join(
        random.choice(
            string.ascii_lowercase + string.ascii_uppercase + string.digits
        )
        for _ in range(16)
    )
