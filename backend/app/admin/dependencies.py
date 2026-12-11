from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.core.enums import Permission, RoleName

from app.sources.dependencies import user_has_any_role

from app.users.dependencies import CurrentUser, require_permissions
from app.users.exceptions import InsufficientRolePermissionError
from app.users.models import User


def require_root_user(current_user: CurrentUser) -> User:
    """
    Restricts critical operations (such as full database restore) strictly to ROOT.
    """
    is_root: bool = user_has_any_role(current_user, frozenset({RoleName.ROOT}))
    if not is_root:
        raise InsufficientRolePermissionError(
            "Only a user with the ROOT role can perform this operation."
        )
    return current_user


type SettingsManagerUser = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_SETTINGS)),
]

type AuditViewerUser = Annotated[
    User,
    Depends(require_permissions(Permission.VIEW_AUDIT)),
]

type SystemManagerUser = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_SYSTEM)),
]

type BackupExporterUser = Annotated[
    User,
    Depends(require_permissions(Permission.MANAGE_BACKUP)),
]

type RootAdminUser = Annotated[
    User,
    Depends(require_root_user),
]

__all__ = [
    "AuditViewerUser",
    "BackupExporterUser",
    "RootAdminUser",
    "SettingsManagerUser",
    "SystemManagerUser",
    "require_root_user",
]
