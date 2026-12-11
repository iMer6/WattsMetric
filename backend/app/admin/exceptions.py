from app.core.exceptions import (
    BusinessRuleError,
    ConflictError,
    InternalServerError,
    NotFoundError,
)


# 404 Not Found


class SettingNotFoundError(NotFoundError):
    default_message = "Unknown system configuration parameter."


# 409 Conflict


class EntityAlreadyActiveError(ConflictError):
    default_message = "The specified entity is already active."


class EntityNotDeletedError(ConflictError):
    default_message = "The specified entity is not deleted and cannot be restored."


# 422 Unprocessable Entity


class InvalidSettingValueError(BusinessRuleError):
    default_message = (
        "Configuration parameter value has invalid type or is out of bounds."
    )


class RestoreConfirmationRequiredError(BusinessRuleError):
    default_message = "Database restore requires explicit confirmation."


class BackupFormatError(BusinessRuleError):
    default_message = "Invalid or corrupted backup file structure."


class BackupRevisionMismatchError(BusinessRuleError):
    default_message = (
        "Backup schema revision does not match current database revision."
    )


class InvalidRetentionPeriodError(BusinessRuleError):
    default_message = (
        "Telemetry retention period is below the minimum allowed value."
    )


# 500 Internal Server Error


class AdminDatabaseError(InternalServerError):
    default_message = "Administrative database operation failed."
