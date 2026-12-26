"""Health check endpoints."""
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db

router = APIRouter()


@router.get("/")
async def health_check() -> Dict[str, str]:
    """Basic liveness check (no dependencies touched)."""
    return {"status": "healthy", "service": "safepay-api"}


@router.get("/ready")
async def readiness_check(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Readiness: database reachable + trained model present.

    Deliberately does not instantiate FraudDetector — that would retrain
    the dummy fallback model on every probe. Predictions still work
    without a trained model file (dummy fallback), so a missing file is
    reported, not fatal.
    """
    try:
        db.execute(text("SELECT 1"))
        database_ok = True
    except Exception as exc:
        return {"status": "not_ready", "database_ok": False, "error": str(exc)}

    model_file_present = Path(settings.MODEL_PATH).exists()
    return {
        "status": "ready",
        "database_ok": database_ok,
        "model_file_present": model_file_present,
        "model_loaded": model_file_present,
        "model_version": settings.VERSION,
    }
