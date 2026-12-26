"""Analytics endpoints."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.prediction import Prediction
from app.models.transaction import Transaction
from app.services.prediction_service import PredictionService
from app.services.transaction_service import TransactionService

router = APIRouter()


@router.get("/stats")
async def get_stats(
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    """Get transaction statistics for the last N hours."""
    return TransactionService.get_transaction_stats(db, hours=hours)


@router.get("/model-metrics")
async def get_model_metrics(
    model_version: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get model performance metrics."""
    return PredictionService.get_model_metrics(db, model_version=model_version)


@router.get("/fraud-trends")
async def get_fraud_trends(
    hours: int = Query(default=24, ge=1, le=168),
    db: Session = Depends(get_db),
):
    """Get hourly fraud trends.

    Bucketed in Python so the same code runs on PostgreSQL (Docker) and
    SQLite (local dev) — date_trunc/cast-bool are PostgreSQL-only.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)

    rows = (
        db.query(Transaction.timestamp, Prediction.is_fraud)
        .join(Prediction, Transaction.id == Prediction.transaction_id)
        .filter(Transaction.timestamp >= cutoff)
        .all()
    )

    buckets = defaultdict(lambda: {"total": 0, "fraud": 0})
    for timestamp, is_fraud in rows:
        if timestamp.tzinfo is None:  # SQLite returns naive datetimes
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        hour = timestamp.replace(minute=0, second=0, microsecond=0)
        buckets[hour]["total"] += 1
        if is_fraud:
            buckets[hour]["fraud"] += 1

    return [
        {
            "hour": hour.isoformat(),
            "total_transactions": counts["total"],
            "fraud_transactions": counts["fraud"],
            "fraud_rate": counts["fraud"] / counts["total"] if counts["total"] else 0.0,
        }
        for hour, counts in sorted(buckets.items())
    ]
