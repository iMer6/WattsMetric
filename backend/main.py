import logging
from logging import Logger
from contextlib import asynccontextmanager

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from sqlalchemy.orm import configure_mappers
import app.core.models  # noqa: F401

from app.core.config import settings
from app.core.exceptions import register_exception_handlers
from app.core.responses import GLOBAL_RESPONSES, COMMON_RESPONSES

from app.services.health import check_database_connection

from app.users.router import router as users_router
from app.sources.router import router as sources_router
from app.iot.router import router as iot_router
from app.telemetry.router import router as telemetry_router
from app.maintenance.router import router as maintenance_router
from app.admin.router import router as admin_router

logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger: Logger = logging.getLogger("watts_metric.main")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """
    Application lifecycle: initialization at startup
    """
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    configure_mappers()
    logger.info("Running the WattsMetric Backend API")
    yield
    logger.info("Stopping WattsMetric Backend API")


is_production: bool = settings.ENVIRONMENT == "production"
app: FastAPI = FastAPI(
    title=settings.PROJECT_NAME + " API",
    description=f"Backend API for the {settings.PROJECT_NAME} "
                f"power generation monitoring software system",
    version=settings.VERSION,
    lifespan=lifespan,
    
    docs_url=None if is_production else "/docs",
    redoc_url=None if is_production else "/redoc",
    openapi_url=None if is_production else "/openapi.json",
    
    redirect_slashes=False,
    
    swagger_ui_parameters={
        "docExpansion": "none",
        "persistAuthorization": True,
        "defaultModelsExpandDepth": -1,
        "filter": True,
        "tryItOutEnabled": True,
        "displayRequestDuration": True,
    },
    
    responses=GLOBAL_RESPONSES,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type",],
    expose_headers=["Content-Disposition", "X-Total-Count"],
    max_age=86400,
)

register_exception_handlers(app)

app.include_router(
    users_router,
    prefix="/api/v1/users",
    tags=["Users & Auth"],
    responses=COMMON_RESPONSES,
)
app.include_router(
    sources_router,
    prefix="/api/v1/sources",
    tags=["Energy Sources"],
    responses=COMMON_RESPONSES,
)
app.include_router(
    iot_router,
    prefix="/api/v1/iot",
    tags=["IoT Devices"],
    responses=COMMON_RESPONSES,
)
app.include_router(
    telemetry_router,
    prefix="/api/v1/telemetry",
    tags=["Telemetry & Measurement"],
    responses=COMMON_RESPONSES,
)
app.include_router(
    maintenance_router,
    prefix="/api/v1/maintenance",
    tags=["Maintenance"],
    responses=COMMON_RESPONSES,
)
app.include_router(
    admin_router,
    prefix="/api/v1/admin",
    tags=["Administration"],
    responses=COMMON_RESPONSES,
)

app.mount(
    settings.UPLOAD_URL,
    StaticFiles(
        directory=settings.UPLOAD_DIR,
        check_dir=False,
        html=False,
        follow_symlink=False,
    ),
    name="media",
)


@app.get(
    "/health",
    tags=["Service"],
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "Database is disconnected",
            "content": {
                "application/json": {
                    "example": {
                        "status": "unhealthy",
                        "database": "disconnected",
                    },
                },
            },
        },
    },
)
async def health():
    db_is_connected: bool = await check_database_connection()
    if not db_is_connected:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "database": "disconnected",
            }
        )
    
    return {
        "status": "healthy",
        "database": "connected",
    }
