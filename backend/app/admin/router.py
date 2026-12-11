from __future__ import annotations

import ipaddress
from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Path,
    Query,
    Request,
    Response,
    status
)

from app.core.enums import Permission
from app.core.schemas import PaginatedResponse, UtcDatetime

from app.admin import crud
from app.admin.dependencies import (
    AuditViewerUser,
    BackupExporterUser,
    RootAdminUser,
    SettingsManagerUser,
    SystemManagerUser,
)
from app.admin.schemas import (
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

from app.maintenance.schemas import MaintenanceSessionOut

from app.sources.schemas import SourceDetailOut

from app.users.dependencies import DbSession, require_permissions
from app.users.models import User
from app.users.schemas import UserOut

router: APIRouter = APIRouter(tags=["Administration"])


def _client_ip(request: Request) -> str | None:
    forwarded_for: str | None = request.headers.get("X-Forwarded-For")
    candidate: str | None = (
        forwarded_for.split(";")[0].strip()
        if forwarded_for
        else (request.client.host if request.client else None)
    )
    if not candidate:
        return None
    
    try:
        return str(ipaddress.ip_address(candidate))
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
    items = await crud.get_all_settings(db)
    return [SettingOut(**item) for item in items]


@router.put(
    "/settings/{key}",
    response_model=SettingOut,
    summary="Update a system configuration parameter with bounds validation",
)
async def update_system_setting(
    request: Request,
    db: DbSession,
    actor: SettingsManagerUser,
    key: Annotated[str, Path(max_length=100)],
    payload: SettingUpdateRequest,
) -> SettingOut:
    updated = await crud.update_setting(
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
    key: Annotated[str, Path(max_length=100)],
) -> SettingOut:
    reset = await crud.reset_setting(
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
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    actor_id: UUID | None = Query(default=None),
    action: str | None = Query(default=None, max_length=64),
    entity_type: str | None = Query(default=None, max_length=64),
    entity_id: str | None = Query(default=None, max_length=128),
    date_from: UtcDatetime | None = Query(default=None),
    date_to: UtcDatetime | None = Query(default=None),
) -> PaginatedResponse[AuditLogOut]:
    logs, total = await crud.get_audit_logs(
        db,
        skip=skip,
        limit=limit,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        date_from=date_from,
        date_to=date_to,
    )
    response.headers["X-Total-Count"] = str(total)
    return PaginatedResponse[AuditLogOut](
        items=[AuditLogOut.model_validate(item) for item in logs],
        total=total,
        skip=skip,
        limit=limit,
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
    diagnostics = await crud.get_system_diagnostics(db)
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
    backup = await crud.export_backup(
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
    result = await crud.restore_backup(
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
    actor: Annotated[User, Depends(require_permissions(Permission.MANAGE_USERS))],
    user_id: UUID,
    payload: Annotated[UserReactivateRequest | None, Body()] = None,
) -> User:
    effective_payload = payload or UserReactivateRequest()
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
    source = await crud.reactivate_source(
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
    session = await crud.restore_maintenance_session(
        db,
        actor_id=actor.user_id,
        session_id=session_id,
        ip_address=_client_ip(request),
    )
    return MaintenanceSessionOut.model_validate(session)
