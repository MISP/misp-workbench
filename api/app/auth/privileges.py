"""Nobody hands out, or takes over, more than they hold themselves.

The scopes ``users:*``, ``roles:*`` and ``organisations:delete`` say which
kind of thing a caller may change. These checks say which ones: a role is out
of reach, with everyone who has it, when it permits something the caller may
not do.
"""

from app.auth.utils import role_has_scope
from app.models import role as role_models
from app.models import user as user_models
from fastapi import HTTPException, Request, status

# Scopes over nothing but one's own account. Holding them gives no power over
# others, and Org Admin lacks some that every ordinary role has.
_OWN_ACCOUNT_SCOPES = ("auth:login", "users:me")
_OWN_ACCOUNT_RESOURCE = "user_settings:"


def _exceeding(
    request: Request, caller: user_models.User, scopes: list[str] | None
) -> list[str]:
    """Those of ``scopes`` the caller does not hold.

    What they hold is what both their role and the credential of this request
    allow: an API key limited to ``users:update`` must not reach its owner's
    other permissions through the users it can edit, nor a token issued before
    its owner was demoted.
    """
    held = (list(caller.role.scopes or []), request.state.credential_scopes)
    return [
        scope
        for scope in scopes or []
        if scope not in _OWN_ACCOUNT_SCOPES
        and not scope.startswith(_OWN_ACCOUNT_RESOURCE)
        and not all(role_has_scope(granted, scope) for granted in held)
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
    if _exceeding(request, caller, user.role.scopes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"User {user.id} has permissions you do not have",
        )
