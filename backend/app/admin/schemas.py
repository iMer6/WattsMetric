from datetime import timedelta
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    IPvAnyAddress,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from app.core.schemas import ORMBaseModel, StrictRequestModel, UtcDatetime


type SettingValue = StrictInt | StrictFloat | StrictBool
type SettingValueType = Literal["int", "float", "bool"]

MAX_RECOMPUTE_PERIOD: timedelta = timedelta(days=366)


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


class SettingUpdateRequest(StrictRequestModel):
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
    ip_address: IPvAnyAddress = None
    created_at: UtcDatetime


class AuditLogFilterParams(StrictRequestModel):
    skip: int = Field(default=0, ge=0),
    limit: int = Field(default=50, ge=1, le=200),
    actor_id: UUID | None = None,
    action: str | None = Field(default=None, min_length=1, max_length=64),
    entity_type: str | None = Field(default=None, min_length=1, max_length=64),
    entity_id: str | None = Field(default=None, min_length=1, max_length=128),
    date_from: UtcDatetime | None = None,
    date_to: UtcDatetime | None = None
    
    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        is_valid_range: bool = (
            self.date_from is None
            or self.date_to is None
            or self.date_from <= self.date_to
        )
        if not is_valid_range:
            raise ValueError("date_from must be less than or equal to date_to.")
        return self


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
    tables: dict[str, list[dict[str, Any]]] = Field(..., min_length=1)


class BackupRestoreRequest(StrictRequestModel):
    confirm: bool = Field(
        ...,
        description="Must be explicitly set to true to overwrite database tables.",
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


class TelemetryRecomputeRequest(StrictRequestModel):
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
        description="Optional filter for a specific energy source (combined with iot_id via AND).",
    )
    iot_id: UUID | None = Field(
        default=None,
        description="Optional filter for a specific IoT device (combined with source_id via AND).",
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        is_valid_range: bool = self.date_from <= self.date_to
        if not is_valid_range:
            raise ValueError("date_from must be less than or equal to date_to.")
        
        exceeds_max_period: bool = (self.date_to - self.date_from) > MAX_RECOMPUTE_PERIOD
        if exceeds_max_period:
            raise ValueError(
                f"Recomputation period cannot exceed {MAX_RECOMPUTE_PERIOD.days} days per request."
            )
        return self


class TelemetryRecomputeResponse(BaseModel):
    bucket_start: UtcDatetime
    bucket_end: UtcDatetime
    devices_processed: int
    buckets_recomputed: int


class TelemetryCleanupRequest(StrictRequestModel):
    retention_days: int = Field(
        default=90,
        ge=30,
        le=3650,
        description="Delete raw measurements older than this number of days (min 30, max 3650).",
    )


class TelemetryCleanupResponse(BaseModel):
    retention_days: int
    cutoff_utc: UtcDatetime
    deleted_measurements: int
    deleted_orphaned_photos: int


# Entity Reactivation


class UserReactivateRequest(StrictRequestModel):
    assign_default_owner_role: bool = Field(
        default=True,
        description=(
            "Assign OWNER role if the reactivated user has no active roles "
            "(required for account login access)."
        ),
    )
