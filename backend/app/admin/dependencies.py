from collections.abc import Callable
from typing import Annotated, TypeAlias

from fastapi import Depends

from app.core.enums import Permission, RoleName

from app.sources.dependencies import user_has_any_role

from app.users.dependencies import CurrentUser, require_permissions
from app.users.exceptions import InsufficientRolePermissionError
from app.users.models import User


def require_roles(*roles: RoleName) -> Callable[[CurrentUser], User]:
    """
    Restricts endpoint access to users having at least one of the specified roles.
    """
    allowed_roles: frozenset[RoleName] = frozenset(roles)
    
    def _dependency(current_user: CurrentUser) -> User:
        if not user_has_any_role(current_user, allowed_roles):
            roles_list = ", ".join(role.value for role in roles)
            raise InsufficientRolePermissionError(
                f"Only a user with role [{roles_list}] can perform this operation."
            )
        
        return current_user
    
    return _dependency


require_root_user = require_roles(RoleName.ROOT)


SettingsManagerUser: TypeAlias = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_SETTINGS)),
]

AuditViewerUser: TypeAlias = Annotated[
    User,
    Depends(require_permissions(Permission.VIEW_AUDIT)),
]

SystemManagerUser: TypeAlias = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_SYSTEM)),
]

BackupExporterUser: TypeAlias = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_BACKUP)),
]

RootAdminUser: TypeAlias = Annotated[
    User,
    Depends(require_root_user),
]

UsersManagerUser: TypeAlias = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_USERS))
]

__all__ = [
    "AuditViewerUser",
    "BackupExporterUser",
    "RootAdminUser",
    "SettingsManagerUser",
    "SystemManagerUser",
    "UsersManagerUser",
    "require_root_user",
]
