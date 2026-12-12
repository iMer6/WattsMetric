from __future__ import annotations

import ipaddress
from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Path,
    Query,
    Request,
    Response,
    status
)

from app.core.schemas import PaginatedResponse

from app.admin import crud
from app.admin.dependencies import (
    AuditViewerUser,
    BackupExporterUser,
    RootAdminUser,
    SettingsManagerUser,
    SystemManagerUser,
    UsersManagerUser,
)
from app.admin.schemas import (
    AuditLogFilterParams,
    AuditLogOut,
    BackupPayload,
    BackupRestoreResponse,
    BackupRestoreRequest,
    SettingOut,
    SettingUpdateRequest,
    SystemStatusOut,
    TelemetryCleanupRequest,
    TelemetryCleanupResponse,
    TelemetryRecomputeRequest,
    TelemetryRecomputeResponse,
    UserReactivateRequest,
)
from app.maintenance.models import MaintenanceSession

from app.maintenance.schemas import MaintenanceSessionOut
from app.sources.models import Source

from app.sources.schemas import SourceDetailOut

from app.users.dependencies import DbSession
from app.users.models import User
from app.users.schemas import UserOut

router: APIRouter = APIRouter(tags=["Administration"])


SettingKeyPath = Annotated[
    str,
    Path(
        min_length=1, max_length=100,
        pattern=r"^[a-zA-Z0-9._-]+$",
        description="Unique configuration parameter key.",
    ),
]


def _client_ip(request: Request) -> str | None:
    """
    Extracts and validates the client's IP address from an incoming HTTP request.
    
    Checks the `X-Forwarded-For` header first (taking the leftmost IP address,
    which represents the original client behind proxies/load balancers).
    
    If the header is absent or empty, falls back to `request.client.host`.
    
    The extracted address is then normalised and validated using the `ipaddress` module.
    
    Args:
        request: The incoming HTTP request.
    
    Returns:
        The normalised IPv4 or IPv6 address as a string if valid,
        or `None` if the ip address cannot be determined or fails validation.
    """
    forwarded_for: str | None = request.headers.get("X-Forwarded-For")
    
    ip: str | None
    
    if forwarded_for:
        ip = forwarded_for.split(",")[0].strip()
    else:
        ip = request.client.host if request.client else None
    
    if not ip:
        return None
    
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return None


# System Settings


@router.get(
    "/settings",
    response_model=list[SettingOut],
    summary="List all dynamic system configuration parameters",
)
async def list_system_settings(
    db: DbSession,
    _: SettingsManagerUser,
) -> list[SettingOut]:
    items: list[dict[str, Any]] = await crud.get_all_settings(db)
    settings: list[SettingOut] = [SettingOut(**item) for item in items]
    return settings


@router.patch(
    "/settings/{key}",
    response_model=SettingOut,
    summary="Update a system configuration parameter with bounds validation",
)
async def update_system_setting(
    request: Request,
    db: DbSession,
    actor: SettingsManagerUser,
    key: SettingKeyPath,
    payload: SettingUpdateRequest,
) -> SettingOut:
    updated: dict[str, Any] = await crud.update_setting(
        db,
        actor_id=actor.user_id,
        key=key,
        raw_value=payload.value,
        ip_address=_client_ip(request),
    )
    return SettingOut(**updated)


@router.delete(
    "/settings/{key}",
    response_model=SettingOut,
    summary="Reset a configuration parameter to its default value",
)
async def reset_system_setting(
    request: Request,
    db: DbSession,
    actor: SettingsManagerUser,
    key: SettingKeyPath,
) -> SettingOut:
    reset: dict[str, Any] = await crud.reset_setting(
        db,
        actor_id=actor.user_id,
        key=key,
        ip_address=_client_ip(request),
    )
    return SettingOut(**reset)


# Audit Log


@router.get(
    "/audit",
    response_model=PaginatedResponse[AuditLogOut],
    summary="Query paginated administrative audit logs",
)
async def list_audit_logs(
    response: Response,
    db: DbSession,
    _: AuditViewerUser,
    filters: Annotated[AuditLogFilterParams, Query()],
) -> PaginatedResponse[AuditLogOut]:
    logs, total = await crud.get_audit_logs(
        db,
        skip=filters.skip,
        limit=filters.limit,
        actor_id=filters.actor_id,
        action=filters.action,
        entity_type=filters.entity_type,
        entity_id=filters.entity_id,
        date_from=filters.date_from,
        date_to=filters.date_to,
    )
    response.headers["X-Total-Count"] = str(total)
    return PaginatedResponse[AuditLogOut](
        items=[AuditLogOut.model_validate(item) for item in logs],
        total=total,
        skip=filters.skip,
        limit=filters.limit,
    )


# System Diagnostics


@router.get(
    "/system",
    response_model=SystemStatusOut,
    summary="Get comprehensive server, database, storage, and domain health metrics",
)
async def get_system_status(
    db: DbSession,
    _: SystemManagerUser,
) -> SystemStatusOut:
    diagnostics: dict[str, Any] = await crud.get_system_diagnostics(db)
    return SystemStatusOut(**diagnostics)


# Backup & Restore


@router.get(
    "/backup",
    response_model=BackupPayload,
    summary="Export full logical JSON database backup",
)
async def create_database_backup(
    request: Request,
    response: Response,
    db: DbSession,
    actor: BackupExporterUser,
) -> BackupPayload:
    backup: dict[str, Any] = await crud.export_backup(
        db,
        actor_id=actor.user_id,
        ip_address=_client_ip(request),
    )
    response.headers["Cache-Control"] = "no-store"
    return BackupPayload(**backup)


@router.post(
    "/restore",
    response_model=BackupRestoreResponse,
    summary="Atomically restore database from a JSON backup (ROOT only)",
)
async def restore_database_backup(
    request: Request,
    db: DbSession,
    actor: RootAdminUser,
    payload: BackupRestoreRequest,
) -> BackupRestoreResponse:
    result: dict[str, Any] = await crud.restore_backup(
        db,
        actor_id=actor.user_id,
        confirm=payload.confirm,
        backup_data=payload.backup,
        ip_address=_client_ip(request),
    )
    return BackupRestoreResponse(**result)


# Telemetry Maintenance


@router.post(
    "/telemetry/recompute",
    response_model=TelemetryRecomputeResponse,
    summary="Idempotently recompute hourly energy and sensor aggregates",
)
async def recompute_aggregates(
    request: Request,
    db: DbSession,
    actor: SystemManagerUser,
    payload: TelemetryRecomputeRequest,
) -> TelemetryRecomputeResponse:
    result: dict[str, Any] = await crud.recompute_time_aggregates(
        db,
        actor_id=actor.user_id,
        date_from=payload.date_from,
        date_to=payload.date_to,
        source_id=payload.source_id,
        iot_id=payload.iot_id,
        ip_address=_client_ip(request),
    )
    return TelemetryRecomputeResponse(**result)


@router.post(
    "/telemetry/cleanup",
    response_model=TelemetryCleanupResponse,
    summary="Purge raw measurements and soft-deleted photos older than retention period",
)
async def cleanup_telemetry(
    request: Request,
    db: DbSession,
    actor: SystemManagerUser,
    payload: TelemetryCleanupRequest,
) -> TelemetryCleanupResponse:
    result: dict[str, Any] = await crud.cleanup_old_telemetry(
        db,
        actor_id=actor.user_id,
        retention_days=payload.retention_days,
        ip_address=_client_ip(request),
    )
    return TelemetryCleanupResponse(**result)


# Entity Reactivation & Soft-Delete Management


@router.post(
    "/users/{user_id}/reactivate",
    response_model=UserOut,
    summary="Reactivate a deactivated user account",
)
async def reactivate_user_account(
    request: Request,
    db: DbSession,
    actor: UsersManagerUser,
    user_id: UUID,
    payload: Annotated[UserReactivateRequest | None, Body()] = None,
) -> User:
    effective_payload: UserReactivateRequest = payload or UserReactivateRequest()
    return await crud.reactivate_user(
        db,
        actor_id=actor.user_id,
        target_user_id=user_id,
        assign_default_owner_role=effective_payload.assign_default_owner_role,
        ip_address=_client_ip(request),
    )


@router.post(
    "/sources/{source_id}/reactivate",
    response_model=SourceDetailOut,
    summary="Restore an archived (soft-deleted) energy source",
)
async def reactivate_energy_source(
    request: Request,
    db: DbSession,
    actor: SystemManagerUser,
    source_id: UUID,
) -> SourceDetailOut:
    source: Source = await crud.reactivate_source(
        db,
        actor_id=actor.user_id,
        source_id=source_id,
        ip_address=_client_ip(request),
    )
    return SourceDetailOut.model_validate(source)


@router.delete(
    "/maintenance-sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Soft-delete an erroneous maintenance session",
)
async def admin_delete_maintenance_session(
    request: Request,
    db: DbSession,
    actor: SystemManagerUser,
    session_id: UUID,
) -> Response:
    await crud.soft_delete_maintenance_session(
        db,
        actor_id=actor.user_id,
        session_id=session_id,
        ip_address=_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/maintenance-sessions/{session_id}/restore",
    response_model=MaintenanceSessionOut,
    summary="Restore a soft-deleted maintenance session",
)
async def admin_restore_maintenance_session(
    request: Request,
    db: DbSession,
    actor: SystemManagerUser,
    session_id: UUID,
) -> MaintenanceSessionOut:
    session: MaintenanceSession = await crud.restore_maintenance_session(
        db,
        actor_id=actor.user_id,
        session_id=session_id,
        ip_address=_client_ip(request),
    )
    return MaintenanceSessionOut.model_validate(session)
