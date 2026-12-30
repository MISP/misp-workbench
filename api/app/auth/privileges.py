"""Nobody hands out, or takes over, more than they hold themselves, and only
full admins act outside their own organisation.

The scopes ``users:*``, ``roles:*`` and ``organisations:*`` say which kind of
thing a caller may change. These checks say which ones: users and
organisations other than the caller's own are out of reach, and so is a role,
with everyone who has it, when it permits something the caller may not do.
Roles are shared by every organisation, so changing one takes a full admin.
"""

from app.auth.utils import role_has_scope
from app.models import role as role_models
from app.models import user as user_models
from fastapi import HTTPException, Request, status

# Scopes over nothing but one's own account. Holding them gives no power over
# others, and Org Admin lacks some that every ordinary role has.
_OWN_ACCOUNT_SCOPES = ("auth:login", "users:me")
_OWN_ACCOUNT_RESOURCE = "user_settings:"


def is_full_admin(caller: user_models.User) -> bool:
    """Whether the caller's role permits everything, in every organisation.

    Goes by the role alone: an API key of a full admin works across
    organisations, within its own scopes.
    """
    return "*" in (caller.role.scopes or [])


def check_full_admin(caller: user_models.User) -> None:
    if not is_full_admin(caller):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a full admin can do this: it affects every organisation",
        )


def check_own_organisation(caller: user_models.User, org_id: int) -> None:
    if not is_full_admin(caller) and org_id != caller.org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a full admin can do this outside their own organisation",
        )


def may(request: Request, caller: user_models.User, scope: str) -> bool:
    """Whether both the caller's role and the credential of this request
    permit ``scope``: an API key shows no more than its own scopes allow,
    whoever owns it."""
    held = (list(caller.role.scopes or []), request.state.credential_scopes)
    return all(role_has_scope(granted, scope) for granted in held)


def _exceeding(
    request: Request, caller: user_models.User, scopes: list[str] | None
) -> list[str]:
    """Those of ``scopes`` the caller does not hold.

    What they hold is what both their role and the credential of this request
    allow: an API key limited to ``users:update`` must not reach its owner's
    other permissions through the users it can edit, nor a token issued before
    its owner was demoted.
    """
    return [
        scope
        for scope in scopes or []
        if scope not in _OWN_ACCOUNT_SCOPES
        and not scope.startswith(_OWN_ACCOUNT_RESOURCE)
        and not may(request, caller, scope)
    ]


def check_can_grant(
    request: Request, caller: user_models.User, scopes: list[str] | None
) -> None:
    exceeding = _exceeding(request, caller, scopes)
    if exceeding:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Scopes exceed your own: {', '.join(exceeding)}",
        )


def check_can_manage_role(
    request: Request, caller: user_models.User, role: role_models.Role
) -> None:
    if _exceeding(request, caller, role.scopes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"The role {role.name} has permissions you do not have",
        )


def check_can_manage_user(
    request: Request, caller: user_models.User, user: user_models.User
) -> None:
    check_own_organisation(caller, user.org_id)
    if _exceeding(request, caller, user.role.scopes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User {user.id} has permissions you do not have",
        )
