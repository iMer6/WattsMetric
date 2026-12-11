from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from app.core.schemas import ORMBaseModel, UtcDatetime

type SettingValue = StrictInt | StrictFloat | StrictBool
type SettingValueType = Literal["int", "float", "bool"]


# System Settings


class SettingOut(BaseModel):
    key: str
    value: SettingValue
    default_value: SettingValue
    value_type: SettingValueType
    min_value: int | float | None = None
    max_value: int | float | None = None
    description: str
    is_default: bool
    updated_by: UUID | None = None
    updated_at: UtcDatetime | None = None


class SettingUpdateRequest(BaseModel):
    value: SettingValue = Field(
        ...,
        description="New configuration parameter value within allowed bounds.",
    )


# Audit Logs


class AuditLogOut(ORMBaseModel):
    audit_id: UUID
    actor_id: UUID | None = None
    action: str
    entity_type: str
    entity_id: str | None = None
    details: dict[str, Any] | None = None
    ip_address: str | None = None
    created_at: UtcDatetime


# System Diagnostics


class DatabaseStatusOut(BaseModel):
    connected: bool
    alembic_revision: str | None = None
    database_size_bytes: int
    pool_size: int | None = None
    pool_checked_out: int | None = None
    pool_overflow: int | None = None


class StorageStatusOut(BaseModel):
    photo_files_count: int
    total_size_bytes: int


class DomainCountersOut(BaseModel):
    users_total: int
    users_active: int
    users_inactive: int
    sources_total: int
    sources_active: int
    sources_archived: int
    sources_by_status: dict[str, int]
    iot_devices_total: int
    iot_devices_active: int
    iot_devices_online: int
    iot_devices_offline: int
    maintenance_sessions_active: int
    maintenance_sessions_unsynced: int
    maintenance_sessions_deleted: int
    measurements_total: int
    time_aggregates_total: int


class SystemStatusOut(BaseModel):
    project_name: str
    version: str
    environment: str
    uptime_seconds: float
    server_time: UtcDatetime
    database: DatabaseStatusOut
    storage: StorageStatusOut
    counters: DomainCountersOut


# Backup & Restore


class BackupPayload(BaseModel):
    format: str = Field(..., min_length=1, max_length=64)
    version: str = Field(..., min_length=1, max_length=32)
    alembic_revision: str | None = None
    exported_at: UtcDatetime
    exported_by: UUID
    tables: dict[str, list[dict[str, Any]]]


class BackupRestoreRequest(BaseModel):
    confirm: bool = Field(
        default=False,
        description=(
            "Must be explicitly set to true to overwrite database tables."
        ),
    )
    backup: BackupPayload = Field(
        ...,
        description="Previously exported WattsMetric JSON backup payload.",
    )


class BackupRestoreResponse(BaseModel):
    status: Literal["restored"] = "restored"
    alembic_revision: str | None = None
    restored_rows: dict[str, int]


# Telemetry Maintenance


class TelemetryRecomputeRequest(BaseModel):
    date_from: UtcDatetime = Field(
        ...,
        description="Inclusive start of UTC period for aggregate recomputation.",
    )
    date_to: UtcDatetime = Field(
        ...,
        description="Inclusive end of UTC period for aggregate recomputation.",
    )
    source_id: UUID | None = Field(
        default=None,
        description=(
            "Optional filter for a specific energy source "
            "(combined with iot_id via AND)."
        ),
    )
    iot_id: UUID | None = Field(
        default=None,
        description=(
            "Optional filter for a specific IoT device "
            "(combined with source_id via AND)."
        ),
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> TelemetryRecomputeRequest:
        is_valid_range: bool = self.date_from <= self.date_to
        if not is_valid_range:
            raise ValueError("date_from must be less than or equal to date_to.")
        
        exceeds_max_period: bool = (self.date_to - self.date_from).days > 366
        if exceeds_max_period:
            raise ValueError(
                "Recomputation period cannot exceed 366 days per request."
            )
        return self


class TelemetryRecomputeResponse(BaseModel):
    bucket_start: UtcDatetime
    bucket_end: UtcDatetime
    devices_processed: int
    buckets_recomputed: int


class TelemetryCleanupRequest(BaseModel):
    retention_days: int = Field(
        default=90, ge=30, le=3650,
        description=(
            "Delete raw measurements older than this number of days "
            "(min 30, max 3650)."
        ),
    )


class TelemetryCleanupResponse(BaseModel):
    retention_days: int
    cutoff_utc: UtcDatetime
    deleted_measurements: int
    deleted_orphaned_photos: int


# Entity Reactivation


class UserReactivateRequest(BaseModel):
    assign_default_owner_role: bool = Field(
        default=True,
        description=(
            "Assign OWNER role if the reactivated user has no active roles "
            "(required for account login access)."
        ),
    )
