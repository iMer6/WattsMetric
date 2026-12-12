from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_async_session
from app.core.enums import Permission, RoleName
from app.users import crud
from app.users.exceptions import (
    InsufficientRolePermissionError,
    InvalidCredentialsError,
    UserDeactivatedError,
    UserNotFoundError,
)
from app.users.models import User

oauth2_scheme: OAuth2PasswordBearer = OAuth2PasswordBearer(
    tokenUrl="/api/v1/users/auth/token"
)

ROLE_PERMISSIONS: dict[str, frozenset[Permission]] = {
    RoleName.ROOT.value: frozenset(Permission),
    RoleName.ADMIN.value: frozenset({
        Permission.VIEW_SOURCES,
        Permission.VIEW_ANALYTICS,
        Permission.VERIFY_CALCULATIONS,
        Permission.VIEW_ALERTS,
        Permission.MANAGE_ALERTS_RULES,
        Permission.USE_LLM_DIAGNOSTICS,
        Permission.REPLAY_TEST_PROFILES,
        Permission.VIEW_MAINTENANCE_LOGS,
        Permission.CREATE_MAINTENANCE_LOGS,
        Permission.COMMISSION_IOT_NODES,
        Permission.MANAGE_IOT_DEVICES,
        Permission.VIEW_REPORTS,
        Permission.CREATE_REPORTS,
        Permission.VIEW_USERS,
        Permission.CREATE_USERS,
        Permission.MANAGE_USERS,
        Permission.MANAGE_ROLES,
        Permission.MANAGE_SETTINGS,
        Permission.VIEW_AUDIT,
        Permission.MANAGE_SYSTEM,
        Permission.MANAGE_BACKUP,
    }),
    RoleName.OWNER.value: frozenset({
        Permission.VIEW_SOURCES,
        Permission.VIEW_ANALYTICS,
        Permission.VIEW_ALERTS,
        Permission.MANAGE_ALERTS_RULES,
        Permission.USE_LLM_DIAGNOSTICS,
        Permission.VIEW_MAINTENANCE_LOGS,
        Permission.MANAGE_IOT_DEVICES,
        Permission.VIEW_REPORTS,
        Permission.CREATE_REPORTS,
    }),
    RoleName.ENGINEER.value: frozenset({
        Permission.VIEW_SOURCES,
        Permission.VIEW_ALERTS,
        Permission.VIEW_MAINTENANCE_LOGS,
        Permission.CREATE_MAINTENANCE_LOGS,
        Permission.COMMISSION_IOT_NODES,
        Permission.MANAGE_IOT_DEVICES,
    }),
    RoleName.DISPATCHER.value: frozenset({
        Permission.VIEW_SOURCES,
        Permission.VIEW_ANALYTICS,
        Permission.VERIFY_CALCULATIONS,
        Permission.VIEW_ALERTS,
        Permission.MANAGE_ALERTS_RULES,
        Permission.USE_LLM_DIAGNOSTICS,
        Permission.REPLAY_TEST_PROFILES,
        Permission.VIEW_MAINTENANCE_LOGS,
        Permission.VIEW_REPORTS,
        Permission.CREATE_REPORTS,
    }),
}


def get_user_permissions(user: User) -> set[Permission]:
    permissions: set[Permission] = set()
    for role in user.roles:
        permissions.update(
            ROLE_PERMISSIONS.get(role.role_name, frozenset())
        )
    return permissions


def ensure_user_permissions(
    user: User,
    required_permissions: tuple[Permission, ...],
) -> None:
    user_perms: set[Permission] = get_user_permissions(user)
    missing_perms: list[str] = [
        perm.value
        for perm in required_permissions
        if perm not in user_perms
    ]
    is_missing_permissions: bool = bool(missing_perms)

    if is_missing_permissions:
        missing_str: str = ", ".join(missing_perms)
        raise InsufficientRolePermissionError(
            f"Missing required permissions: {missing_str}"
        )


def user_has_system_role(user: User) -> bool:
    return any(
        role.role_name in {
            RoleName.ROOT.value,
            RoleName.ADMIN.value
        }
        for role in user.roles
    )


def user_has_any_role(
    user: User,
    allowed_roles: frozenset[RoleName]
) -> bool:
    allowed_values: set[str] = {role.value for role in allowed_roles}
    has_any_role: bool = any(
        role.role_name in allowed_values
        for role in user.roles
    )
    return has_any_role


async def get_current_active_user(
    db: Annotated[AsyncSession, Depends(get_async_session)],
    token: Annotated[str, Depends(oauth2_scheme)],
) -> User:
    try:
        user: User = await crud.get_current_user_from_jwt(db, token=token)
    except (InvalidCredentialsError, UserNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={
                "WWW-Authenticate": "Bearer"
            },
        ) from exc
    except UserDeactivatedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=exc.default_message,
        ) from exc

    if not user.can_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive or has no assigned roles.",
        )
    return user


type CurrentUser = Annotated[
    User, Depends(get_current_active_user)
]

type DbSession = Annotated[
    AsyncSession, Depends(get_async_session)
]


def require_permissions(
    *required: Permission,
) -> Callable[[CurrentUser], Coroutine[Any, Any, User]]:
    async def _permission_dependency(current_user: CurrentUser) -> User:
        user_perms: set[Permission] = get_user_permissions(current_user)
        has_required_permissions: bool = set(required).issubset(user_perms)
        
        if not has_required_permissions:
            raise InsufficientRolePermissionError(
                "Missing required permissions: "
                + ", ".join(permission.value for permission in required)
            )
        return current_user

    return _permission_dependency
