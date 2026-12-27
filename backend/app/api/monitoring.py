"""Drift monitoring endpoints.

Stateless by design: the caller supplies the reference window (typically
the model's validation window) and the current window, and gets back a
graded report. A scheduler can run this hourly over the last hour of
traffic without the API holding any monitoring state of its own.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.monitoring.drift import DriftMonitor, DriftThresholds

router = APIRouter()


class DriftCheckRequest(BaseModel):
    reference: Dict[str, List[float]] = Field(
        ..., description="Reference samples per feature"
    )
    current: Dict[str, List[float]] = Field(
        ..., description="Current-window samples per feature"
    )
    psi_warn: Optional[float] = None
    psi_alert: Optional[float] = None
    ks_d_warn: Optional[float] = None
    ks_d_alert: Optional[float] = None
    ks_p_value: Optional[float] = None


@router.post("/drift")
async def check_drift(payload: DriftCheckRequest):
    """Grade drift between a reference window and current traffic."""
    defaults = DriftThresholds()
    thresholds = DriftThresholds(
        psi_warn=payload.psi_warn if payload.psi_warn is not None else defaults.psi_warn,
        psi_alert=payload.psi_alert if payload.psi_alert is not None else defaults.psi_alert,
        ks_d_warn=payload.ks_d_warn if payload.ks_d_warn is not None else defaults.ks_d_warn,
        ks_d_alert=payload.ks_d_alert if payload.ks_d_alert is not None else defaults.ks_d_alert,
        ks_p_value=payload.ks_p_value if payload.ks_p_value is not None else defaults.ks_p_value,
    )
    try:
        monitor = DriftMonitor(payload.reference, thresholds=thresholds)
        report = monitor.check(payload.current)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return report.to_dict()


@router.get("/drift/thresholds")
async def drift_thresholds():
    """The default grading thresholds, for dashboards and documentation."""
    t = DriftThresholds()
    return {
        "psi_warn": t.psi_warn,
        "psi_alert": t.psi_alert,
        "ks_d_warn": t.ks_d_warn,
        "ks_d_alert": t.ks_d_alert,
        "ks_p_value": t.ks_p_value,
    }
