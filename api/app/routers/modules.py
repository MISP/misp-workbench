from typing import Optional

from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import modules as modules_repository
from app.schemas import module as module_schemas
from app.schemas import user as user_schemas
from fastapi import APIRouter, Depends, HTTPException, Security, status
from sqlalchemy.orm import Session

router = APIRouter()


async def get_modules_parameters(
    enabled: Optional[bool] = None,
):
    return {"enabled": enabled}


@router.get("/modules/", response_model=list[module_schemas.Module])
async def get_modules(
    params: dict = Depends(get_modules_parameters),
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:read"]
    ),
) -> list[module_schemas.Module]:

    return modules_repository.get_modules(db, params["enabled"])


def _own_settings(settings) -> module_schemas.UserModuleSettings:
    return module_schemas.UserModuleSettings(
        module_name=settings.module_name, keys=sorted(settings.config)
    )


@router.get(
    "/modules/user-settings", response_model=list[module_schemas.UserModuleSettings]
)
def get_user_module_settings(
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:query"]
    ),
):
    """The modules the caller has settings of their own for, without the values."""
    return [
        _own_settings(settings)
        for settings in modules_repository.get_all_user_module_settings(db, user.id)
    ]


@router.put(
    "/modules/{module_name}/user-settings",
    response_model=module_schemas.UserModuleSettings,
)
def set_user_module_settings(
    module_name: str,
    settings: module_schemas.UserModuleSettingsUpdate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:query"]
    ),
):
    """Have the caller's queries to a module use these credentials instead of
    the shared ones. Replaces all they had for it. Other settings, such as URLs,
    are refused: only an administrator sets those."""
    try:
        return _own_settings(
            modules_repository.set_user_module_settings(
                db, user.id, module_name, settings.config
            )
        )
    except modules_repository.NotAUserSettingError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error))
    except modules_repository.ModuleNotEnabledError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))


@router.delete(
    "/modules/{module_name}/user-settings", status_code=status.HTTP_204_NO_CONTENT
)
def delete_user_module_settings(
    module_name: str,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:query"]
    ),
):
    """Go back to the shared credentials of a module."""
    modules_repository.delete_user_module_settings(db, user.id, module_name)


@router.patch("/modules/{module_name}")
async def update_module(
    module_name: str,
    module: module_schemas.ModuleSettingsUpdate,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:update"]
    ),
):
    return modules_repository.update_module(
        db=db, module_name=module_name, module=module
    )


@router.post("/modules/query")
def query_module(
    query: module_schemas.ModuleQuery,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["modules:query"]
    ),
):
    try:
        return modules_repository.query_module(db, query=query, user_id=user.id)
    except modules_repository.ModuleNotEnabledError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
