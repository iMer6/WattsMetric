import logging
from logging import Logger

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger: Logger = logging.getLogger("watts_metric.exceptions")


class BaseError(Exception):
    """Base exception for all business logic."""
    status_code: int = status.HTTP_400_BAD_REQUEST
    default_message: str = "Application error"
    
    def __init__(self, message: str | None = None) -> None:
        self.message = message or self.default_message
        super().__init__(self.message)


class NotFoundError(BaseError):
    status_code: int = status.HTTP_404_NOT_FOUND
    default_message: str = "Resource not found"


class ConflictError(BaseError):
    status_code: int = status.HTTP_409_CONFLICT
    default_message: str = "Resource conflict"


class InsufficientPermissionError(BaseError):
    status_code: int = status.HTTP_403_FORBIDDEN
    default_message: str = "Permission denied"


class BusinessRuleError(BaseError):
    status_code: int = status.HTTP_422_UNPROCESSABLE_CONTENT
    default_message: str = "Business rule violation"


class InternalServerError(BaseError):
    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    default_message: str = "Internal operation failed"


def register_exception_handlers(app: FastAPI) -> None:
    """Registers unified handlers for domain, validation, and unexpected errors."""
    
    @app.exception_handler(BaseError)
    async def app_exception_handler(
        request: Request,
        exc: BaseError
    ) -> JSONResponse:
        is_internal_server_error: bool = (
            exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
        )
        if is_internal_server_error:
            logger.exception(
                "Internal domain error on %s %s: %s",
                request.method,
                request.url.path,
                exc,
            )
            detail: str = "Internal server error"
        else:
            logger.warning(
                "Domain error [%d] on %s %s: %s",
                exc.status_code,
                request.method,
                request.url.path,
                exc.message,
            )
            detail: str = exc.message
        
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        errors = exc.errors()
        
        if errors:
            first_error = errors[0]
            loc: str = ".".join(
                str(part)
                for part in first_error.get("loc", [])
                if part != "body"
            )
            
            msg = first_error.get("msg", "Invalid value")
            detail = f"{loc}: {msg}" if loc else msg
        else:
            detail: str = "Validation error"
        
        logger.warning(
            "Validation error on %s %s: %s",
            request.method,
            request.url.path,
            detail,
        )
        
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": detail},
        )
    
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        logger.exception(
            "Unhandled server exception on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )
