"""Main FastAPI application."""
import logging
import math
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import models  # noqa: F401  (registers tables on Base.metadata)
from app.api import api_router
from app.config import settings
from app.database import Base, engine
from app.middleware import RateLimitMiddleware, RequestContextMiddleware

logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create tables on startup; keep serving /health if the DB is down."""
    logger.info(f"Starting {settings.PROJECT_NAME} v{settings.VERSION}")
    try:
        Base.metadata.create_all(bind=engine)
        logger.info("Database tables ready")
    except Exception as exc:  # DB unreachable: report via /health/ready
        logger.error(f"Could not create database tables: {exc}", exc_info=True)
    if settings.WARM_MODEL_ON_STARTUP:
        # Load (or build the fallback) model once per process at startup
        # so the first prediction doesn't pay for it and every worker
        # behaves identically. The detector is read-only after load,
        # which keeps request handling stateless and replica-safe.
        try:
            from app.api.predictions import get_fraud_detector

            detector = get_fraud_detector()
            app.state.fraud_detector = detector
            logger.info("Fraud model warm (source=%s)", detector.model_source)
        except Exception as exc:
            logger.error(f"Model warm-up failed, will load lazily: {exc}", exc_info=True)
    logger.info("API documentation available at /docs")
    yield
    logger.info("Shutting down SafePay API")


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Real-time credit card fraud detection API with explainability",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Order matters: last added is outermost. Request IDs/logging wrap
# everything (429s still get an X-Request-ID); CORS sits inside that
# but outside rate limiting so preflight requests aren't throttled.
app.add_middleware(RateLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestContextMiddleware)

app.include_router(api_router, prefix=settings.API_V1_PREFIX)


@app.get("/")
async def root():
    """Service index so the bare API URL isn't a 404."""
    return {
        "service": "safepay-api",
        "version": settings.VERSION,
        "docs": "/docs",
        "health": f"{settings.API_V1_PREFIX}/health/",
    }


def _json_safe(value):
    """Replace non-finite floats (which JSON cannot encode) with strings."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc: RequestValidationError):
    """422 for bad input — including non-finite numbers.

    FastAPI's default handler serialises the offending input value into
    the error body; for an ``Infinity``/``NaN`` amount that value is not
    JSON-encodable, so the default handler itself raised and the client
    got a 500 for what is plainly a client error. Sanitise first.
    """
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder(_json_safe(exc.errors()))},
    )


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    """Global exception handler."""
    logger.error(f"Unhandled exception: {exc}", exc_info=True)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
