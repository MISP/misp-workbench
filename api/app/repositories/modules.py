import json
import logging
import re
from functools import lru_cache

import requests
from fastapi import HTTPException, status

from app.models import module as module_models
from app.schemas import module as module_schemas
from app.settings import Settings, get_settings
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The settings users may have of their own: who they are to the service a module
# asks. Everything else is the administrator's, above all what decides where
# misp-modules connects to or which files it reads. Modules name those in too
# many ways (url, custom_API, nameserver, region, ...) to list them instead.
_CREDENTIAL = re.compile(
    r"(key|secret|token|password|pass|username|login|email|license"
    r"|client_?id|api_id|api_user|user_id)$",
    re.IGNORECASE,
)


def is_user_setting(key: str) -> bool:
    return bool(_CREDENTIAL.search(key)) and "proxy" not in key.lower()


def get_modules_service_url(settings: Settings = get_settings()):
    return f"http://{settings.Modules.host}:{settings.Modules.port}"


def _unreachable(error: requests.RequestException) -> HTTPException:
    logger.warning("misp-modules unreachable: %s", error)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The enrichment modules service (misp-modules) can't be reached.",
    )


@lru_cache
def get_modules(db: Session, enabled: bool = None):
    modules = []

    # get modules from api
    try:
        req = requests.get(f"{get_modules_service_url()}/modules")
    except requests.RequestException as error:
        raise _unreachable(error) from error

    rawModules = json.loads(req.text)

    # get configured modules from db
    db_module_configs = db.scalars(select(module_models.ModuleSettings)).all()

    for rawModule in rawModules:
        moduleMeta = module_schemas.ModuleMeta(
            version=(
                str(rawModule["meta"]["version"])
                if "version" in rawModule["meta"]
                else None
            ),
            author=rawModule["meta"]["author"],
            description=rawModule["meta"]["description"],
            module_type=rawModule["meta"]["module-type"],
            config=(
                rawModule["meta"]["config"] if "config" in rawModule["meta"] else None
            ),
        )

        moduleAttributes = module_schemas.ModuleAttributes(
            input=(
                rawModule["mispattributes"]["input"]
                if "input" in rawModule["mispattributes"]
                else (
                    rawModule["mispattributes"]["inputSource"]
                    if "inputSource" in rawModule["mispattributes"]
                    else []
                )
            ),
            output=(
                rawModule["mispattributes"]["output"]
                if "output" in rawModule["mispattributes"]
                else []
            ),
            format=(
                rawModule["mispattributes"]["format"]
                if "format" in rawModule["mispattributes"]
                else None
            ),
            user_config=(
                rawModule["mispattributes"]["userConfig"]
                if "userConfig" in rawModule["mispattributes"]
                else None
            ),
        )

        db_module_config = next(
            (m for m in db_module_configs if m.module_name == rawModule["name"]), None
        )

        module = module_schemas.Module(
            name=rawModule["name"],
            type=rawModule["type"],
            misp_attributes=moduleAttributes,
            meta=moduleMeta,
            enabled=(db_module_config.enabled if db_module_config else False),
            config=db_module_config.config if db_module_config else None,
            user_settings=(
                [key for key in moduleMeta.config if is_user_setting(key)]
                if isinstance(moduleMeta.config, list)
                else []
            ),
        )

        modules.append(module)

    if enabled is not None:
        modules = [m for m in modules if m.enabled == enabled]

    return modules


def get_module_config(db: Session, module_name: str):
    db_module_config = db.scalars(
        select(module_models.ModuleSettings).filter_by(module_name=module_name).limit(1)
    ).first()

    return db_module_config if db_module_config else None


def get_all_user_module_settings(
    db: Session, user_id: int
) -> list[module_models.UserModuleSettings]:
    return db.scalars(
        select(module_models.UserModuleSettings)
        .filter_by(user_id=user_id)
        .order_by(module_models.UserModuleSettings.module_name)
    ).all()


def get_user_module_settings(
    db: Session, user_id: int, module_name: str
) -> module_models.UserModuleSettings | None:
    return db.scalars(
        select(module_models.UserModuleSettings).filter_by(
            user_id=user_id, module_name=module_name
        )
    ).first()


def set_user_module_settings(
    db: Session, user_id: int, module_name: str, config: dict
) -> module_models.UserModuleSettings:
    _get_enabled_module_config(db, module_name)
    refused = sorted(key for key in config if not is_user_setting(key))
    if refused:
        raise NotAUserSettingError(refused)

    settings = get_user_module_settings(db, user_id, module_name)
    if settings is None:
        settings = module_models.UserModuleSettings(
            user_id=user_id, module_name=module_name
        )
    settings.config = config
    db.add(settings)
    db.commit()
    db.refresh(settings)
    return settings


def delete_user_module_settings(db: Session, user_id: int, module_name: str) -> None:
    db.execute(
        delete(module_models.UserModuleSettings).filter_by(
            user_id=user_id, module_name=module_name
        )
    )
    db.commit()


def update_module(
    db: Session,
    module_name: str,
    module: module_schemas.ModuleSettingsUpdate,
):
    # get module by name
    db_module_config = get_module_config(db, module_name)

    if db_module_config is None:
        db_module_config = module_models.ModuleSettings(
            module_name=module_name, config={}
        )

    if module.enabled is not None:
        db_module_config.enabled = module.enabled

    if module.config is not None:
        db_module_config.config = module.config

    db.add(db_module_config)
    db.commit()
    db.refresh(db_module_config)

    return True


class ModuleNotEnabledError(Exception):
    def __init__(self, module_name: str):
        super().__init__(f"Module {module_name!r} is not enabled")


class NotAUserSettingError(Exception):
    def __init__(self, keys: list[str]):
        super().__init__(f"Only an administrator can set: {', '.join(keys)}")


def _get_enabled_module_config(
    db: Session, module_name: str
) -> module_models.ModuleSettings:
    db_module_config = get_module_config(db, module_name)
    if db_module_config is None or db_module_config.enabled is not True:
        raise ModuleNotEnabledError(module_name)
    return db_module_config


def query_module(
    db: Session,
    query: module_schemas.ModuleQuery,
    user_id: int | None = None,
):
    """Ask a module about an attribute, with the user's own settings for it if
    they have any."""
    return _query(db, query.module, {"attribute": query.attribute}, user_id)


def query_module_with_object(
    db: Session, module_name: str, misp_object: dict, user_id: int | None = None
):
    """Ask a module that takes a whole object, in MISP format. Its answer is
    like that to an attribute."""
    return _query(db, module_name, {"object": misp_object}, user_id)


def _query(db: Session, module_name: str, subject: dict, user_id: int | None):
    config = _get_enabled_module_config(db, module_name).config

    # Their credentials instead of all the shared ones, never a mix of both. The
    # rest, such as the URL to connect to, stays the administrator's.
    if user_id is not None:
        own = get_user_module_settings(db, user_id, module_name)
        if own is not None:
            config = {
                **{k: v for k, v in (config or {}).items() if not is_user_setting(k)},
                **own.config,
            }

    # Only what is asked about: some modules go by which key is there.
    payload = {"module": module_name, **subject, "config": config}

    url = f"{get_modules_service_url()}/query"
    logger.info("query misp-module: %s" % module_name)
    try:
        req = requests.post(url, json.dumps(payload))
    except requests.RequestException as error:
        raise _unreachable(error) from error

    return req.json()
