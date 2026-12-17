from typing import Any
from fastapi import status
from pydantic import BaseModel, Field

from app.core.exceptions import (
    BaseError,
    BusinessRuleError,
    ConflictError,
    InsufficientPermissionError,
    InternalServerError,
    NotFoundError,
)


class ErrorResponse(BaseModel):
    detail: str = Field(..., examples=["Resource not found"])


def _error_from_exc(
    exc_class: type[BaseError],
    description: str,
) -> dict[int, dict[str, Any]]:
    return {
        exc_class.status_code: {
            "model": ErrorResponse,
            "description": description,
            "content": {
                "application/json": {
                    "example": {"detail": exc_class.default_message},
                }
            }
        }
    }


def _error_response(description: str, example: str) -> dict[str, Any]:
    return {
        "model": ErrorResponse,
        "description": description,
        "content": {
            "application/json": {
                "example": {"detail": example},
            }
        }
    }


GLOBAL_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_503_SERVICE_UNAVAILABLE: _error_response(
        "Service Unavailable -- database or external service is down",
        "Service temporarily unavailable",
    ),
    **_error_from_exc(
        InternalServerError,
        "Internal Server Error -- unexpected server failure",
    ),
}

AUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: _error_response(
        "Unauthorized -- missing, invalid or expired auth token",
        "Could not validate credentials",
    ),
    **_error_from_exc(
        InsufficientPermissionError,
        "Forbidden -- insufficient permissions to access this resource",
    ),
}

RESOURCE_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_error_from_exc(
        NotFoundError,
        "Not Found -- the requested resource does not exist",
    ),
    **_error_from_exc(
        ConflictError,
        "Conflict -- resource already exists or state conflict",
    ),
    **_error_from_exc(
        BusinessRuleError,
        "Unprocessable Content -- validation error or business rule violation",
    ),
}

COMMON_RESPONSES: dict[int | str, dict[str, Any]] = {
    **AUTH_RESPONSES,
    **RESOURCE_RESPONSES,
}
