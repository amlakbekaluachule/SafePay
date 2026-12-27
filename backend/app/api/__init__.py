"""API endpoints."""
from fastapi import APIRouter
from app.api import predictions, transactions, analytics, health, stream, monitoring, cases

api_router = APIRouter()

api_router.include_router(health.router, prefix="/health", tags=["health"])
api_router.include_router(predictions.router, prefix="/predictions", tags=["predictions"])
api_router.include_router(transactions.router, prefix="/transactions", tags=["transactions"])
api_router.include_router(analytics.router, prefix="/analytics", tags=["analytics"])
api_router.include_router(stream.router, prefix="/stream", tags=["stream"])
api_router.include_router(monitoring.router, prefix="/monitoring", tags=["monitoring"])
api_router.include_router(cases.router, prefix="/cases", tags=["cases"])

