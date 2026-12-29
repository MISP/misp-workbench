from app.auth.privileges import (
    check_can_manage_role,
    check_can_manage_user,
    check_own_organisation,
    is_full_admin,
)
from app.auth.security import get_current_active_user
from app.db.session import get_db
from app.repositories import roles as roles_repository
from app.repositories import users as users_repository
from app.schemas import user as user_schemas
from app.services import audit
from fastapi import APIRouter, Depends, HTTPException, Request, Security, status
from sqlalchemy.orm import Session

AUDITED_USER_FIELDS = ("email", "org_id", "role_id", "disabled")

router = APIRouter()


def _check_assignable_role(request: Request, db: Session, caller, role_id: int) -> None:
    role = roles_repository.get_role_by_id(db, role_id)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Role not found"
        )
    check_can_manage_role(request, caller, role)


def _get_manageable_user(request: Request, db: Session, caller, user_id: int):
    db_user = users_repository.get_user_by_id(db, user_id=user_id)
    if db_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    check_can_manage_user(request, caller, db_user)
    return db_user


@router.get("/users/", response_model=list[user_schemas.User])
def get_users(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["users:read"]),
):
    return users_repository.get_users(
        db, skip=skip, limit=limit, org_id=None if is_full_admin(user) else user.org_id
    )


@router.get("/users/me", response_model=user_schemas.User)
def get_current_user(
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["users:me"]),
):
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Not enough permissions"
        )
    return user


@router.get("/users/{user_id}", response_model=user_schemas.User)
def get_user_by_id(
    user_id: int,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(get_current_active_user, scopes=["users:read"]),
):
    db_user = users_repository.get_user_by_id(db, user_id=user_id)
    if db_user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    check_own_organisation(user, db_user.org_id)
    return db_user


@router.post(
    "/users/", response_model=user_schemas.User, status_code=status.HTTP_201_CREATED
)
def create_user(
    user_request: user_schemas.UserCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["users:create"]
    ),
):
    check_own_organisation(user, user_request.org_id)
    _check_assignable_role(request, db, user, user_request.role_id)
    db_user = users_repository.get_user_by_email(db, email=user_request.email)
    if db_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered"
        )
    return users_repository.create_user(db=db, user=user_request)


@router.patch("/users/{user_id}", response_model=user_schemas.User)
def update_user(
    user_id: int,
    user: user_schemas.UserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: user_schemas.User = Security(
        get_current_active_user, scopes=["users:update"]
    ),
):
    db_user = _get_manageable_user(request, db, current_user, user_id)
    if user.org_id is not None:
        check_own_organisation(current_user, user.org_id)
    if user.role_id is not None:
        _check_assignable_role(request, db, current_user, user.role_id)

    before = {f: getattr(db_user, f) for f in AUDITED_USER_FIELDS}
    updated = users_repository.update_user(db=db, user_id=user_id, user=user)
    after = {f: getattr(updated, f) for f in AUDITED_USER_FIELDS}

    changes = {
        f: {"before": before[f], "after": after[f]}
        for f in AUDITED_USER_FIELDS
        if before[f] != after[f]
    }
    if changes:
        audit.record(
            db,
            action="user.updated",
            resource_type="user",
            resource_id=updated.id,
            actor_user_id=current_user.id,
            request=request,
            metadata={"changes": changes},
        )
        db.commit()

    return updated


@router.post("/users/{user_id}/reset-password", response_model=user_schemas.User)
def reset_user_password(
    user_id: int,
    reset_request: user_schemas.UserResetPassword,
    request: Request,
    db: Session = Depends(get_db),
    current_user: user_schemas.User = Security(
        get_current_active_user, scopes=["users:update"]
    ),
):
    _get_manageable_user(request, db, current_user, user_id)
    return users_repository.reset_user_password(
        db=db, user_id=user_id, password=reset_request.password
    )


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: user_schemas.User = Security(
        get_current_active_user, scopes=["users:delete"]
    ),
):
    _get_manageable_user(request, db, user, user_id)
    return users_repository.delete_user(db=db, user_id=user_id)
