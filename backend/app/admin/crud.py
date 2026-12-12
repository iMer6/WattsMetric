from __future__ import annotations

import asyncio
import time
import uuid

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from itertools import islice
from pathlib import Path
from typing import Any, TypeVar, cast
from uuid import UUID

from sqlalchemy import Column, Table, and_, delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.engine import CursorResult

from app.core.config import settings
from app.core.db import Base, engine
from app.core.enums import RoleName, SourceStatus
from app.core.utils import escape_like

from app.admin.exceptions import (
    AdminDatabaseError,
    BackupFormatError,
    BackupRevisionMismatchError,
    EntityAlreadyActiveError,
    EntityNotDeletedError,
    InvalidRetentionPeriodError,
    InvalidSettingValueError,
    RestoreConfirmationRequiredError,
    SettingNotFoundError,
)
from app.admin.models import AppSetting, AuditLog
from app.admin.schemas import AuditLogFilterParams, BackupPayload

from app.iot.models import IoTDevice
from app.iot.exceptions import IoTDeviceNotFoundError

from app.maintenance.exceptions import MaintenanceSessionNotFoundError
from app.maintenance.models import MaintenancePhoto, MaintenanceSession

from app.sources.models import Source
from app.sources.exceptions import SourceNotFoundError

from app.telemetry.exceptions import InvalidTimeRangeError
from app.telemetry.models import Measurement, TimeAggregate

from app.users.crud import get_user_by_id
from app.users.exceptions import UserNotFoundError
from app.users.models import Role, User, UserRole

BACKUP_FORMAT: str = "WattsMetricBackup"
BACKUP_VERSION: str = "1.0"
MIN_RETENTION_DAYS: int = 30
MAX_RETENTION_DAYS: int = 3650
MAX_RECOMPUTE_DAYS: int = 366
INSERT_BATCH_SIZE: int = 1000
APP_START_TIME: float = time.time()

T = TypeVar("T")


def _batched[T](
    iterable: Iterable[T],
    batch_size: int,
) -> Iterable[list[T]]:
    iterator: Iterator[T] = iter(iterable)
    while batch := list(islice(iterator, batch_size)):
        yield batch


@dataclass(frozen=True)
class SettingSpec:
    value_type: type[int | float | bool]
    default: int | float | bool
    min_val: int | float | None
    max_val: int | float | None
    description: str


SETTINGS_SPEC: dict[str, SettingSpec] = {
    "telemetry_gap_multiplier": SettingSpec(
        value_type=float,
        default=2.0, min_val=1.1, max_val=10.0,
        description=(
            "Polling interval multiplier used "
            "to automatically detect is_gap telemetry breaks."
        ),
    ),
    "device_offline_after_seconds": SettingSpec(
        value_type=int,
        default=300, min_val=30, max_val=86400,
        description=(
            "Duration without packets from ESP32 (s) "
            "after which the device is considered offline."
        ),
    ),
    "max_raw_query_days": SettingSpec(
        value_type=int,
        default=31, min_val=1, max_val=90,
        description=(
            "Maximum time range (days) allowed for a single raw measurements query."
        ),
    ),
    "max_aggregates_query_days": SettingSpec(
        value_type=int,
        default=366, min_val=7, max_val=1825,
        description=(
            "Maximum time range (days) allowed for a single hourly aggregates query."
        ),
    ),
    "telemetry_retention_days": SettingSpec(
        value_type=int,
        default=90, min_val=MIN_RETENTION_DAYS, max_val=MAX_RETENTION_DAYS,
        description=(
            "Minimum retention period (days) for raw measurements before purging."
        ),
    ),
    "power_drop_threshold_pct": SettingSpec(
        value_type=float,
        default=25.0, min_val=5.0, max_val=90.0,
        description=(
            "Relative actual power drop threshold (%) required to trigger an alert."
        ),
    ),
    "min_illumination_for_alert_lux": SettingSpec(
        value_type=int,
        default=5000, min_val=500, max_val=50000,
        description=(
            "Minimum illumination level (lux) "
            "required to trigger power generation drop alerts."
        ),
    ),
    "max_photo_size_mb": SettingSpec(
        value_type=int,
        default=settings.MAX_PHOTO_SIZE_MB, min_val=1, max_val=50,
        description="Maximum file size (MB) for a maintenance inspection photo.",
    ),
    "login_max_attempts": SettingSpec(
        value_type=int,
        default=settings.LOGIN_MAX_ATTEMPTS, min_val=3, max_val=50,
        description=(
            "Maximum number of failed login attempts allowed "
            "within the lockout window."
        ),
    ),
    "login_window_seconds": SettingSpec(
        value_type=int,
        default=settings.LOGIN_WINDOW_SECONDS, min_val=60, max_val=3600,
        description=(
            "Duration (s) of the time window for counting failed login attempts."
        ),
    ),
}


# Audit Helper


def record_audit_log(
    db: AsyncSession,
    *,
    actor_id: UUID | None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    entry: AuditLog = AuditLog(
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
        ip_address=ip_address,
    )
    db.add(entry)
    return entry


# Settings Administration


def _normalise_setting_key(key: str) -> str:
    normalised: str = key.strip().lower()
    is_registered_setting: bool = normalised in SETTINGS_SPEC
    if not is_registered_setting:
        raise SettingNotFoundError(f"Setting '{key}' is not registered.")
    return normalised


def validate_setting_value(key: str, raw_value: Any) -> int | float | bool:
    normalised_key: str = _normalise_setting_key(key)
    spec: SettingSpec = SETTINGS_SPEC[normalised_key]

    expects_bool: bool = spec.value_type is bool
    if expects_bool:
        is_valid_bool: bool = isinstance(raw_value, bool)
        if not is_valid_bool:
            raise InvalidSettingValueError(f"Setting '{normalised_key}' expects a boolean value.")
        return raw_value

    is_invalid_number: bool = (
        isinstance(raw_value, bool)
        or not isinstance(raw_value, (int, float))
    )
    if is_invalid_number:
        raise InvalidSettingValueError(f"Setting '{normalised_key}' expects a numeric value.")

    typed_value: int | float
    expects_int: bool = spec.value_type is int
    if expects_int:
        is_non_integer_float: bool = (
            isinstance(raw_value, float)
            and not raw_value.is_integer()
        )
        if is_non_integer_float:
            raise InvalidSettingValueError(f"Setting '{normalised_key}' expects an integer value.")
        typed_value = int(raw_value)
    else:
        typed_value = float(raw_value)

    is_below_min: bool = (
        spec.min_val is not None
        and typed_value < spec.min_val
    )
    if is_below_min:
        raise InvalidSettingValueError(
            f"Setting '{normalised_key}' must be >= {spec.min_val} (got {typed_value})."
        )

    is_above_max: bool = (
        spec.max_val is not None
        and typed_value > spec.max_val
    )
    if is_above_max:
        raise InvalidSettingValueError(
            f"Setting '{normalised_key}' must be <= {spec.max_val} (got {typed_value})."
        )

    return typed_value


async def get_effective_setting(
    db: AsyncSession,
    key: str
) -> dict[str, Any] | list[Any] | str | int | float | bool | None:
    normalised_key: str = _normalise_setting_key(key)
    row: AppSetting | None = await db.get(AppSetting, normalised_key)
    
    effective_setting:  dict[str, Any] | list[Any] | str | int | float | bool | None = (
        row.value
        if row is not None
        else SETTINGS_SPEC[normalised_key].default
    )
    return effective_setting


def _serialize_setting(key: str, row: AppSetting | None) -> dict[str, Any]:
    spec: SettingSpec = SETTINGS_SPEC[key]
    current_value: Any = row.value if row is not None else spec.default
    return {
        "key": key,
        "value": current_value,
        "default_value": spec.default,
        "value_type": spec.value_type.__name__,
        "min_value": spec.min_val,
        "max_value": spec.max_val,
        "description": spec.description,
        "is_default": row is None or current_value == spec.default,
        "updated_by": row.updated_by if row is not None else None,
        "updated_at": row.updated_at if row is not None else None,
    }


async def get_all_settings(db: AsyncSession) -> list[dict[str, Any]]:
    rows_result = await db.scalars(select(AppSetting))
    rows_by_key: dict[str, AppSetting] = {row.key: row for row in rows_result.all()}
    return [
        _serialize_setting(key, rows_by_key.get(key))
        for key in SETTINGS_SPEC
    ]


async def update_setting(
    db: AsyncSession,
    *,
    actor_id: UUID,
    key: str,
    raw_value: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    normalised_key: str = _normalise_setting_key(key)
    validated_value: int | float | bool = validate_setting_value(normalised_key, raw_value)
    spec: SettingSpec = SETTINGS_SPEC[normalised_key]
    now_utc: datetime = datetime.now(timezone.utc)

    stmt = (
        select(AppSetting)
        .where(AppSetting.key == normalised_key)
        .with_for_update()
    )
    row: AppSetting | None = await db.scalar(stmt)
    old_value: Any = row.value if row is not None else spec.default

    is_new_row: bool = row is None
    if is_new_row:
        row = AppSetting(
            key=normalised_key,
            value=validated_value,
            description=spec.description,
            updated_by=actor_id,
            updated_at=now_utc,
        )
        db.add(row)
    else:
        row.value = validated_value
        row.description = spec.description
        row.updated_by = actor_id
        row.updated_at = now_utc

    record_audit_log(
        db,
        actor_id=actor_id,
        action="SETTING_UPDATED",
        entity_type="app_setting",
        entity_id=normalised_key,
        details={"old": old_value, "new": validated_value},
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError(
            "Failed to update configuration parameter."
        ) from exc

    return _serialize_setting(normalised_key, row)


async def reset_setting(
    db: AsyncSession,
    *,
    actor_id: UUID,
    key: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    normalised_key: str = _normalise_setting_key(key)

    stmt = (
        select(AppSetting)
        .where(AppSetting.key == normalised_key)
        .with_for_update()
    )
    row: AppSetting | None = await db.scalar(stmt)
    default_value: Any = SETTINGS_SPEC[normalised_key].default
    old_value: Any = row.value if row is not None else default_value

    has_custom_override: bool = row is not None
    if has_custom_override:
        await db.delete(row)

    record_audit_log(
        db,
        actor_id=actor_id,
        action="SETTING_RESET",
        entity_type="app_setting",
        entity_id=normalised_key,
        details={
            "old": old_value,
            "new": default_value
        },
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError(
            "Failed to reset configuration parameter."
        ) from exc

    return _serialize_setting(normalised_key, None)


# Audit Log Queries

async def get_audit_logs(
    db: AsyncSession,
    *,
    filters: AuditLogFilterParams | None = None,
) -> tuple[list[AuditLog], int]:
    filter_params: AuditLogFilterParams = filters or AuditLogFilterParams()
    conditions: list[Any] = []

    has_actor_filter: bool = filter_params.actor_id is not None
    if has_actor_filter:
        conditions.append(
            AuditLog.actor_id == filter_params.actor_id
        )

    has_action_filter: bool = bool(
        filter_params.action and filter_params.action.strip()
    )
    if has_action_filter:
        conditions.append(
            AuditLog.action == filter_params.action.strip().upper()
        )

    has_entity_type_filter: bool = bool(
        filter_params.entity_type and filter_params.entity_type.strip()
    )
    if has_entity_type_filter:
        conditions.append(
            AuditLog.entity_type == filter_params.entity_type.strip()
        )

    has_entity_id_filter: bool = bool(
        filter_params.entity_id and filter_params.entity_id.strip()
    )
    if has_entity_id_filter:
        escaped: str = f"%{escape_like(filter_params.entity_id.strip())}%"
        conditions.append(AuditLog.entity_id.ilike(escaped, escape="\\"))

    has_date_from_filter: bool = filter_params.date_from is not None
    if has_date_from_filter:
        conditions.append(
            AuditLog.created_at >= filter_params.date_from.astimezone(timezone.utc)
        )

    has_date_to_filter: bool = filter_params.date_to is not None
    if has_date_to_filter:
        conditions.append(
            AuditLog.created_at <= filter_params.date_to.astimezone(timezone.utc)
        )

    count_stmt = (
        select(func.count(AuditLog.audit_id))
        .where(*conditions)
    )
    total: int = int((await db.scalar(count_stmt)) or 0)

    is_empty_result: bool = total == 0
    if is_empty_result:
        return [], 0

    stmt = (
        select(AuditLog)
        .where(*conditions)
        .order_by(
            AuditLog.created_at.desc(),
            AuditLog.audit_id.asc(),
        )
        .offset(filter_params.skip)
        .limit(filter_params.limit)
    )
    items: list[AuditLog] = list((await db.scalars(stmt)).all())
    return items, total


# System Diagnostics


async def _get_alembic_revision(db: AsyncSession) -> str | None:
    try:
        revision: str | None = await db.scalar(
            text("SELECT version_num FROM alembic_version LIMIT 1")
        )
        return revision
    except SQLAlchemyError:
        return None


def _scan_upload_dir_sync(upload_dir: Path) -> tuple[int, int]:
    dir_exists: bool = upload_dir.exists()
    if not dir_exists:
        return 0, 0

    file_count: int = 0
    total_bytes: int = 0
    for path in upload_dir.rglob("*"):
        is_regular_file: bool = path.is_file()
        if is_regular_file:
            file_count += 1
            total_bytes += path.stat().st_size
    return file_count, total_bytes


async def get_system_diagnostics(db: AsyncSession) -> dict[str, Any]:
    now_utc: datetime = datetime.now(timezone.utc)
    offline_after_sec: int = int(
        await get_effective_setting(db, "device_offline_after_seconds")
    )
    online_cutoff: datetime = now_utc - timedelta(seconds=offline_after_sec)

    alembic_rev: str | None = await _get_alembic_revision(db)
    db_size: int = int(
        (await db.scalar(text("SELECT pg_database_size(current_database())"))) or 0
    )

    pool = engine.pool
    pool_size: int | None = pool.size() if hasattr(pool, "size") else None
    pool_checked_out: int | None = (
        pool.checkedout() if hasattr(pool, "checkedout") else None
    )
    pool_overflow: int | None = (
        pool.overflow() if hasattr(pool, "overflow") else None
    )

    photo_files_count, storage_bytes = await asyncio.to_thread(
        _scan_upload_dir_sync,
        Path(settings.UPLOAD_DIR),
    )

    users_total: int = int((await db.scalar(select(func.count(User.user_id)))) or 0)
    users_active: int = int(
        (
            await db.scalar(
                select(func.count(User.user_id))
                .where(User.is_active.is_(True))
            )
        ) or 0
    )

    sources_total: int = int((await db.scalar(select(func.count(Source.source_id)))) or 0)
    sources_active: int = int(
        (
            await db.scalar(
                select(func.count(Source.source_id))
                .where(Source.is_active.is_(True))
            )
        ) or 0
    )

    status_rows = (
        await db.execute(
            select(
                Source.source_status,
                func.count(Source.source_id)
            )
            .where(Source.is_active.is_(True))
            .group_by(Source.source_status)
        )
    ).all()
    sources_by_status: dict[str, int] = {
        (status_enum.value if isinstance(status_enum, Enum) else str(status_enum)): count
        for status_enum, count in status_rows
    }

    iot_total: int = int(
        (await db.scalar(select(func.count(IoTDevice.iot_id)))) or 0
    )
    iot_active: int = int(
        (
            await db.scalar(
                select(func.count(IoTDevice.iot_id))
                .where(IoTDevice.is_active.is_(True))
            )
        )
        or 0
    )
    iot_online: int = int(
        (
            await db.scalar(
                select(func.count(IoTDevice.iot_id))
                .where(
                    and_(
                        IoTDevice.is_active.is_(True),
                        IoTDevice.last_seen_at.is_not(None),
                        IoTDevice.last_seen_at >= online_cutoff,
                    )
                )
            )
        )
        or 0
    )

    maint_active: int = int(
        (
            await db.scalar(
                select(func.count(MaintenanceSession.session_id))
                .where(MaintenanceSession.deleted_at.is_(None))
            )
        )
        or 0
    )
    maint_unsynced: int = int(
        (
            await db.scalar(
                select(func.count(MaintenanceSession.session_id))
                .where(
                    and_(
                        MaintenanceSession.deleted_at.is_(None),
                        MaintenanceSession.is_synced.is_(False),
                    )
                )
            )
        )
        or 0
    )
    maint_deleted: int = int(
        (
            await db.scalar(
                select(func.count(MaintenanceSession.session_id))
                .where(MaintenanceSession.deleted_at.is_not(None))
            )
        )
        or 0
    )

    measurements_total: int = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(Measurement)
            )
        ) or 0
    )
    aggregates_total: int = int(
        (
            await db.scalar(
                select(func.count())
                .select_from(TimeAggregate)
            )
        ) or 0
    )

    return {
        "project_name": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "environment": settings.ENVIRONMENT,
        "uptime_seconds": round(time.time() - APP_START_TIME, 2),
        "server_time": now_utc,
        "database": {
            "connected": True,
            "alembic_revision": alembic_rev,
            "database_size_bytes": db_size,
            "pool_size": pool_size,
            "pool_checked_out": pool_checked_out,
            "pool_overflow": pool_overflow,
        },
        "storage": {
            "photo_files_count": photo_files_count,
            "total_size_bytes": storage_bytes,
        },
        "counters": {
            "users_total": users_total,
            "users_active": users_active,
            "users_inactive": users_total - users_active,
            "sources_total": sources_total,
            "sources_active": sources_active,
            "sources_archived": sources_total - sources_active,
            "sources_by_status": sources_by_status,
            "iot_devices_total": iot_total,
            "iot_devices_active": iot_active,
            "iot_devices_online": iot_online,
            "iot_devices_offline": max(0, iot_active - iot_online),
            "maintenance_sessions_active": maint_active,
            "maintenance_sessions_unsynced": maint_unsynced,
            "maintenance_sessions_deleted": maint_deleted,
            "measurements_total": measurements_total,
            "time_aggregates_total": aggregates_total,
        },
    }


# Backup & Restore


def _encode_db_value(value: Any) -> Any:
    is_null: bool = value is None
    if is_null:
        return None

    is_uuid: bool = isinstance(value, UUID)
    if is_uuid:
        return str(value)

    is_datetime: bool = isinstance(value, datetime)
    if is_datetime:
        return value.isoformat()

    is_date: bool = isinstance(value, date)
    if is_date:
        return value.isoformat()

    is_decimal: bool = isinstance(value, Decimal)
    if is_decimal:
        return str(value)

    is_enum: bool = isinstance(value, Enum)
    if is_enum:
        return value.value

    return value


def _decode_db_value(column: Any, raw_value: Any) -> Any:
    is_null: bool = raw_value is None
    if is_null:
        return None

    py_type = column.type.python_type

    is_uuid_str: bool = py_type is UUID and isinstance(raw_value, str)
    if is_uuid_str:
        return uuid.UUID(raw_value)

    is_datetime_str: bool = py_type is datetime and isinstance(raw_value, str)
    if is_datetime_str:
        return datetime.fromisoformat(raw_value)

    is_date_str: bool = py_type is date and isinstance(raw_value, str)
    if is_date_str:
        return date.fromisoformat(raw_value)

    is_decimal_input: bool = py_type is Decimal and isinstance(
        raw_value, (str, int, float)
    )
    if is_decimal_input:
        return Decimal(str(raw_value))

    is_enum_str: bool = (
        isinstance(py_type, type)
        and issubclass(py_type, Enum)
        and isinstance(raw_value, str)
    )
    if is_enum_str:
        return py_type(raw_value)

    return raw_value


async def export_backup(
    db: AsyncSession,
    *,
    actor_id: UUID,
    ip_address: str | None = None,
) -> dict[str, Any]:
    now_utc: datetime = datetime.now(timezone.utc)
    alembic_rev: str | None = await _get_alembic_revision(db)
    tables_dump: dict[str, list[dict[str, Any]]] = {}

    for table in Base.metadata.sorted_tables:
        rows = (await db.execute(select(table))).mappings().all()
        tables_dump[table.name] = [
            {col_name: _encode_db_value(val) for col_name, val in row.items()}
            for row in rows
        ]

    record_audit_log(
        db,
        actor_id=actor_id,
        action="BACKUP_EXPORTED",
        entity_type="database",
        entity_id=alembic_rev,
        details={
            "tables_count": len(tables_dump),
            "row_counts": {
                name: len(items) for name, items in tables_dump.items()
            },
        },
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to record backup export audit log.") from exc

    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "alembic_revision": alembic_rev,
        "exported_at": now_utc,
        "exported_by": actor_id,
        "tables": tables_dump,
    }


async def restore_backup(
    db: AsyncSession,
    *,
    actor_id: UUID,
    confirm: bool,
    backup_data: BackupPayload | dict[str, Any],
    ip_address: str | None = None,
) -> dict[str, Any]:
    is_confirmed: bool = confirm
    if not is_confirmed:
        raise RestoreConfirmationRequiredError()

    payload: dict[str, Any] = (
        backup_data.model_dump()
        if isinstance(backup_data, BackupPayload)
        else backup_data
    )

    is_valid_header: bool = (
        payload.get("format") == BACKUP_FORMAT
        and payload.get("version") == BACKUP_VERSION
    )
    if not is_valid_header:
        raise BackupFormatError("Unsupported backup format or version.")

    tables_payload = payload.get("tables")
    has_valid_tables_dict: bool = isinstance(tables_payload, dict) and bool(tables_payload)
    if not has_valid_tables_dict:
        raise BackupFormatError("Backup payload is missing a valid 'tables' dictionary.")

    sorted_tables: list[Table] = list(Base.metadata.sorted_tables)
    known_table_names: set[str] = {t.name for t in sorted_tables}
    unknown_tables: set[str] = set(tables_payload.keys()) - known_table_names
    has_unknown_tables: bool = bool(unknown_tables)
    if has_unknown_tables:
        raise BackupFormatError(
            f"Backup contains unknown tables: {', '.join(sorted(unknown_tables))}."
        )

    current_rev: str | None = await _get_alembic_revision(db)
    backup_rev: str | None = payload.get("alembic_revision")
    has_revision_mismatch: bool = bool(
        current_rev and backup_rev and current_rev != backup_rev
    )
    if has_revision_mismatch:
        raise BackupRevisionMismatchError(
            f"Backup revision '{backup_rev}' does not match current revision '{current_rev}'."
        )

    table_names_sql: str = ", ".join(f'"{t.name}"' for t in sorted_tables)
    restored_counts: dict[str, int] = {}

    try:
        await db.execute(
            text(f"TRUNCATE {table_names_sql} RESTART IDENTITY CASCADE")
        )

        for table in sorted_tables:
            raw_rows: list[dict[str, Any]] = tables_payload.get(table.name, [])
            is_table_empty: bool = not raw_rows
            if is_table_empty:
                restored_counts[table.name] = 0
                continue

            table_columns = cast(Iterable[Column[Any]], table.columns)
            cols_by_name: dict[str, Column[Any]] = {
                col.name: col for col in table_columns
            }
            decoded_rows: list[dict[str, Any]] = [
                {
                    col_name: _decode_db_value(cols_by_name[col_name], val)
                    for col_name, val in raw_row.items()
                    if col_name in cols_by_name
                }
                for raw_row in raw_rows
            ]

            for chunk in _batched(decoded_rows, INSERT_BATCH_SIZE):
                await db.execute(table.insert(), chunk)

            restored_counts[table.name] = len(decoded_rows)

        # Synchronize SERIAL / BIGSERIAL sequences after explicit ID inserts
        for table in sorted_tables:
            pk_cols = list(cast(Iterable[Column[Any]], table.primary_key.columns))
            has_single_autoincrement_pk: bool = (
                len(pk_cols) == 1 and pk_cols[0].autoincrement is True
            )
            if has_single_autoincrement_pk:
                pk_name: str = pk_cols[0].name
                seq_name: str | None = await db.scalar(
                    text("SELECT pg_get_serial_sequence(:tbl, :col)"),
                    {"tbl": table.name, "col": pk_name},
                )
                has_sequence: bool = bool(seq_name)
                if has_sequence:
                    await db.execute(
                        text(
                            f'SELECT setval(:seq, '
                            f'COALESCE((SELECT MAX("{pk_name}") FROM "{table.name}"), 1), '
                            f'(SELECT MAX("{pk_name}") FROM "{table.name}") IS NOT NULL)'
                        ),
                        {"seq": seq_name},
                    )

        actor_exists: UUID | None = await db.scalar(
            select(User.user_id)
            .where(User.user_id == actor_id)
        )
        record_audit_log(
            db,
            actor_id=actor_exists,
            action="BACKUP_RESTORED",
            entity_type="database",
            entity_id=current_rev,
            details={
                "restored_rows": restored_counts,
                "initiated_by": str(actor_id),
            },
            ip_address=ip_address,
        )
        await db.commit()
    except (BackupFormatError, BackupRevisionMismatchError):
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        raise AdminDatabaseError(
            "Database restore failed; all changes were rolled back."
        ) from exc

    return {
        "status": "restored",
        "alembic_revision": current_rev,
        "restored_rows": restored_counts,
    }


# Telemetry Maintenance (Recompute & Cleanup)


async def recompute_time_aggregates(
    db: AsyncSession,
    *,
    actor_id: UUID,
    date_from: datetime,
    date_to: datetime,
    source_id: UUID | None = None,
    iot_id: UUID | None = None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    utc_from: datetime = date_from.astimezone(timezone.utc)
    utc_to: datetime = date_to.astimezone(timezone.utc)

    is_invalid_order: bool = utc_from > utc_to
    if is_invalid_order:
        raise InvalidTimeRangeError(
            "'date_from' must be earlier than or equal to 'date_to'."
        )

    exceeds_max_recompute_window: bool = (
        (utc_to - utc_from) > timedelta(days=MAX_RECOMPUTE_DAYS)
    )
    if exceeds_max_recompute_window:
        raise InvalidTimeRangeError(
            f"Recomputation period cannot exceed {MAX_RECOMPUTE_DAYS} days."
        )
    
    has_source_filter: bool = source_id is not None
    if has_source_filter:
        source_exists: UUID | None = await db.scalar(
            select(Source.source_id)
            .where(Source.source_id == source_id)
        )
        source_not_found: bool = source_exists is None
        if source_not_found:
            raise SourceNotFoundError(f"Source {source_id} not found.")
    
    has_iot_filter: bool = iot_id is not None
    if has_iot_filter:
        iot_lookup_filters: list[Any] = [IoTDevice.iot_id == iot_id]
        if has_source_filter:
            iot_lookup_filters.append(IoTDevice.source_id == source_id)
        
        iot_exists: UUID | None = await db.scalar(
            select(IoTDevice.iot_id)
            .where(*iot_lookup_filters)
        )
        iot_not_found: bool = iot_exists is None
        if iot_not_found:
            raise IoTDeviceNotFoundError(f"IoT device {iot_id} not found.")

    bucket_start: datetime = utc_from.replace(minute=0, second=0, microsecond=0)
    bucket_end: datetime = (
        utc_to.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    )

    gap_multiplier: float = float(
        await get_effective_setting(db, "telemetry_gap_multiplier")
    )

    device_filters: list[Any] = []
    if has_source_filter:
        device_filters.append(IoTDevice.source_id == source_id)

    if has_iot_filter:
        device_filters.append(IoTDevice.iot_id == iot_id)

    devices: list[IoTDevice] = list(
        (
            await db.scalars(
                select(IoTDevice)
                .where(*device_filters)
            )
        ).all()
    )
    has_no_devices: bool = not devices
    if has_no_devices:
        return {
            "bucket_start": bucket_start,
            "bucket_end": bucket_end,
            "devices_processed": 0,
            "buckets_recomputed": 0,
        }

    total_buckets: int = 0

    try:
        for device in devices:
            sampling_raw: Any = (device.sensor_config or {}).get(
                "sampling_interval_seconds", 60
            )
            sampling_sec: float = (
                float(sampling_raw)
                if isinstance(sampling_raw, (int, float))
                and not isinstance(sampling_raw, bool)
                and sampling_raw > 0
                else 60.0
            )
            max_gap_sec: float = sampling_sec * gap_multiplier

            meas_stmt = (
                select(Measurement)
                .where(
                    and_(
                        Measurement.iot_id == device.iot_id,
                        Measurement.measured_at >= bucket_start,
                        Measurement.measured_at < bucket_end,
                    )
                )
                .order_by(Measurement.measured_at.asc())
            )
            points: list[Measurement] = list((await db.scalars(meas_stmt)).all())

            # Remove existing aggregate buckets in range for idempotent rebuild
            await db.execute(
                delete(TimeAggregate)
                .where(
                    and_(
                        TimeAggregate.iot_id == device.iot_id,
                        TimeAggregate.bucket >= bucket_start,
                        TimeAggregate.bucket < bucket_end,
                    )
                )
            )

            has_no_points: bool = not points
            if has_no_points:
                continue

            by_bucket: dict[datetime, list[Measurement]] = defaultdict(list)
            energy_by_bucket: dict[datetime, float] = defaultdict(float)
            
            # Integrate continuously across hour boundaries before aggregating
            for idx, point in enumerate(points):
                b_ts: datetime = (
                    point.measured_at
                    .astimezone(timezone.utc)
                    .replace(minute=0, second=0, microsecond=0)
                )
                by_bucket[b_ts].append(point)
                
                is_first_or_gap: bool = idx == 0 or bool(point.is_gap)
                if is_first_or_gap:
                    continue
                
                p_prev: Measurement = points[idx - 1]
                dt_sec: float = (point.measured_at - p_prev.measured_at).total_seconds()
                is_invalid_interval: bool = dt_sec <= 0 or dt_sec > max_gap_sec
                if is_invalid_interval:
                    continue
                
                has_power_readings: bool = (
                    p_prev.voltage is not None
                    and p_prev.current is not None
                    and point.voltage is not None
                    and point.current is not None
                )
                if has_power_readings:
                    power_1: float = float(p_prev.voltage) * float(p_prev.current)
                    power_2: float = float(point.voltage) * float(point.current)
                    energy_by_bucket[b_ts] += (
                        ((power_1 + power_2) / 2.0) * (dt_sec / 3600.0) / 1000.0
                    )
            
            new_aggregates: list[TimeAggregate] = []
            for b_ts, b_points in sorted(by_bucket.items()):
                energy_kwh: float = energy_by_bucket[b_ts]
                voltages = [float(p.voltage) for p in b_points if p.voltage is not None]
                currents = [float(p.current) for p in b_points if p.current is not None]
                temps = [float(p.temperature) for p in b_points if p.temperature is not None]
                luxes = [float(p.illumination) for p in b_points if p.illumination is not None]
                
                new_aggregates.append(
                    TimeAggregate(
                        iot_id=device.iot_id,
                        bucket=b_ts,
                        total_energy=Decimal(str(round(energy_kwh, 3))),
                        avg_voltage=(
                            Decimal(str(round(sum(voltages) / len(voltages), 2)))
                            if voltages
                            else Decimal("0.00")
                        ),
                        avg_current=(
                            Decimal(str(round(sum(currents) / len(currents), 2)))
                            if currents
                            else Decimal("0.00")
                        ),
                        avg_temperature=(
                            Decimal(str(round(sum(temps) / len(temps), 2)))
                            if temps
                            else Decimal("0.00")
                        ),
                        avg_illumination=(
                            Decimal(str(round(sum(luxes) / len(luxes), 2)))
                            if luxes
                            else Decimal("0.00")
                        ),
                    )
                )
            
            db.add_all(new_aggregates)
            total_buckets += len(new_aggregates)
        
        record_audit_log(
            db,
            actor_id=actor_id,
            action="AGGREGATES_RECOMPUTED",
            entity_type="time_aggregates",
            entity_id=str(source_id or iot_id or "all"),
            details={
                "bucket_start": bucket_start.isoformat(),
                "bucket_end": bucket_end.isoformat(),
                "devices_processed": len(devices),
                "buckets_recomputed": total_buckets,
            },
            ip_address=ip_address,
        )
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to recompute time aggregates.") from exc
    
    return {
        "bucket_start": bucket_start,
        "bucket_end": bucket_end,
        "devices_processed": len(devices),
        "buckets_recomputed": total_buckets,
    }


async def cleanup_old_telemetry(
    db: AsyncSession,
    *,
    actor_id: UUID,
    retention_days: int = 90,
    ip_address: str | None = None,
) -> dict[str, Any]:
    is_invalid_retention: bool = not (
        MIN_RETENTION_DAYS <= retention_days <= MAX_RETENTION_DAYS
    )
    if is_invalid_retention:
        raise InvalidRetentionPeriodError(
            f"Retention period must be between {MIN_RETENTION_DAYS} and {MAX_RETENTION_DAYS} days."
        )

    now_utc: datetime = datetime.now(timezone.utc)
    cutoff_utc: datetime = now_utc - timedelta(days=retention_days)

    try:
        del_meas_result = cast(
            CursorResult[Any],
            await db.execute(
                delete(Measurement)
                .where(Measurement.measured_at < cutoff_utc)
            ),
        )
        deleted_measurements: int = del_meas_result.rowcount or 0

        expired_photos_stmt = select(MaintenancePhoto).where(
            and_(
                MaintenancePhoto.deleted_at.is_not(None),
                MaintenancePhoto.deleted_at < cutoff_utc,
            )
        )
        expired_photos: list[MaintenancePhoto] = list(
            (await db.scalars(expired_photos_stmt)).all()
        )

        base_upload_dir: Path = Path(settings.UPLOAD_DIR).resolve()
        upload_prefix: str = settings.UPLOAD_URL.rstrip("/")

        for photo in expired_photos:
            is_local_upload: bool = photo.photo_url.startswith(upload_prefix)
            if is_local_upload:
                rel_part: str = photo.photo_url[len(upload_prefix):].lstrip("/")
                candidate_path: Path = (base_upload_dir / rel_part).resolve()
                is_within_upload_dir: bool = base_upload_dir in candidate_path.parents
                if is_within_upload_dir:
                    await asyncio.to_thread(candidate_path.unlink, missing_ok=True)
            await db.delete(photo)

        deleted_photos_count: int = len(expired_photos)

        record_audit_log(
            db,
            actor_id=actor_id,
            action="TELEMETRY_PURGED",
            entity_type="measurements",
            details={
                "retention_days": retention_days,
                "cutoff_utc": cutoff_utc.isoformat(),
                "deleted_measurements": deleted_measurements,
                "deleted_orphaned_photos": deleted_photos_count,
            },
            ip_address=ip_address,
        )
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to purge expired telemetry data.") from exc

    return {
        "retention_days": retention_days,
        "cutoff_utc": cutoff_utc,
        "deleted_measurements": deleted_measurements,
        "deleted_orphaned_photos": deleted_photos_count,
    }


# Entity Reactivation & Soft-Delete Management


async def reactivate_user(
    db: AsyncSession,
    *,
    actor_id: UUID,
    target_user_id: UUID,
    assign_default_owner_role: bool = True,
    ip_address: str | None = None,
) -> User:
    stmt = (
        select(User)
        .where(User.user_id == target_user_id)
        .options(selectinload(User.roles))
        .with_for_update()
    )
    user: User | None = await db.scalar(stmt)

    user_not_found: bool = user is None
    if user_not_found:
        raise UserNotFoundError(f"User {target_user_id} not found.")

    is_already_active: bool = bool(user.is_active)
    if is_already_active:
        raise EntityAlreadyActiveError(f"User {target_user_id} is already active.")

    user.is_active = True
    assigned_role = None

    should_assign_owner_role: bool = assign_default_owner_role and not user.roles
    if should_assign_owner_role:
        owner_role: Role | None = await db.scalar(
            select(Role).where(Role.role_name == RoleName.OWNER.value)
        )
        owner_role_exists: bool = owner_role is not None
        if owner_role_exists:
            db.add(UserRole(user_id=user.user_id, role_id=owner_role.role_id))
            assigned_role = owner_role.role_name

    record_audit_log(
        db,
        actor_id=actor_id,
        action="USER_REACTIVATED",
        entity_type="user",
        entity_id=str(target_user_id),
        details={"assigned_default_role": assigned_role},
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to reactivate user account.") from exc

    return await get_user_by_id(db, target_user_id)


async def reactivate_source(
    db: AsyncSession,
    *,
    actor_id: UUID,
    source_id: UUID,
    ip_address: str | None = None,
) -> Source:
    stmt = (
        select(Source)
        .where(Source.source_id == source_id)
        .options(selectinload(Source.iot_devices))
        .with_for_update()
    )
    source: Source | None = await db.scalar(stmt)

    source_not_found: bool = source is None
    if source_not_found:
        raise SourceNotFoundError(f"Source {source_id} not found.")

    is_already_active: bool = bool(source.is_active)
    if is_already_active:
        raise EntityAlreadyActiveError(f"Source {source_id} is already active.")

    source.is_active = True
    is_status_inactive: bool = SourceStatus.INACTIVE == source.source_status
    if is_status_inactive:
        source.source_status = SourceStatus.ACTIVE

    record_audit_log(
        db,
        actor_id=actor_id,
        action="SOURCE_RESTORED",
        entity_type="source",
        entity_id=str(source_id),
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to reactivate energy source.") from exc

    return source


async def soft_delete_maintenance_session(
    db: AsyncSession,
    *,
    actor_id: UUID,
    session_id: UUID,
    ip_address: str | None = None,
) -> None:
    now_utc: datetime = datetime.now(timezone.utc)
    stmt = (
        select(MaintenanceSession)
        .where(
            and_(
                MaintenanceSession.session_id == session_id,
                MaintenanceSession.deleted_at.is_(None),
            )
        )
        .options(selectinload(MaintenanceSession.photos))
        .with_for_update()
    )
    session: MaintenanceSession | None = await db.scalar(stmt)

    session_not_found: bool = session is None
    if session_not_found:
        raise MaintenanceSessionNotFoundError(
            f"Active maintenance session {session_id} not found."
        )

    session.deleted_at = now_utc
    session.deleted_by = actor_id
    for photo in session.photos:
        is_photo_active: bool = photo.deleted_at is None
        if is_photo_active:
            photo.deleted_at = now_utc
            photo.deleted_by = actor_id

    record_audit_log(
        db,
        actor_id=actor_id,
        action="MAINTENANCE_SOFT_DELETED",
        entity_type="maintenance_session",
        entity_id=str(session_id),
        details={"source_id": str(session.source_id)},
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to soft-delete maintenance session.") from exc


async def restore_maintenance_session(
    db: AsyncSession,
    *,
    actor_id: UUID,
    session_id: UUID,
    ip_address: str | None = None,
) -> MaintenanceSession:
    stmt = (
        select(MaintenanceSession)
        .where(MaintenanceSession.session_id == session_id)
        .options(
            selectinload(MaintenanceSession.inspectors),
            selectinload(MaintenanceSession.photos),
        )
        .with_for_update()
    )
    session: MaintenanceSession | None = await db.scalar(stmt)

    session_not_found: bool = session is None
    if session_not_found:
        raise MaintenanceSessionNotFoundError(
            f"Maintenance session {session_id} not found."
        )

    is_not_deleted: bool = session.deleted_at is None
    if is_not_deleted:
        raise EntityNotDeletedError(
            f"Maintenance session {session_id} is not deleted."
        )

    deleted_timestamp = session.deleted_at
    session.deleted_at = None
    session.deleted_by = None
    for photo in session.photos:
        deleted_together_with_session: bool = photo.deleted_at == deleted_timestamp
        if deleted_together_with_session:
            photo.deleted_at = None
            photo.deleted_by = None

    record_audit_log(
        db,
        actor_id=actor_id,
        action="MAINTENANCE_RESTORED",
        entity_type="maintenance_session",
        entity_id=str(session_id),
        details={"source_id": str(session.source_id)},
        ip_address=ip_address,
    )

    try:
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        raise AdminDatabaseError("Failed to restore maintenance session.") from exc

    return session
