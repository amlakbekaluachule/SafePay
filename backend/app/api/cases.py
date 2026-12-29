"""Case management endpoints: the analyst review queue.

- ``POST /cases`` -- open a case for a transaction (uses its prediction).
- ``GET  /cases`` -- the queue, priority-ordered; filter by status/analyst.
- ``GET  /cases/summary`` -- open counts by status and priority.
- ``GET  /cases/{id}`` -- case detail with its full decision audit log.
- ``POST /cases/{id}/assign`` -- assign to an analyst.
- ``POST /cases/{id}/decide`` -- approve / block / escalate, with a note.
- ``POST /cases/sandbox/replay`` -- replay labelled history against a
  candidate rule set and get the precision/recall delta vs the baseline
  (defaults to the production-mirroring rule set). Nothing is activated
  by a replay; activation stays a human, out-of-band decision.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.cases.rules import RuleSet, default_ruleset
from app.cases.sandbox import compare_rulesets, records_from_snapshots, replay
from app.cases.shadow_rules import ShadowRuleEvaluator
from app.governance.feedback import collect_labeled_cases, recalibration_report
from app.database import get_db
from app.models.prediction import Prediction
from app.models.transaction import Transaction
from app.services.case_service import CaseService

router = APIRouter()


# -- schemas ---------------------------------------------------------------
class CreateCaseRequest(BaseModel):
    transaction_id: str
    analyst: str = Field(default="system")


class AssignRequest(BaseModel):
    analyst: str


class DecideRequest(BaseModel):
    decision: str = Field(..., description="approve | block | escalate")
    analyst: str
    note: str = Field(default="")


class RulePayload(BaseModel):
    name: str
    feature: str
    op: str
    threshold: float
    weight: float


class RuleSetPayload(BaseModel):
    name: str = "custom"
    alert_threshold: float = 0.5
    rules: List[RulePayload] = []


class SandboxRequest(BaseModel):
    records: List[dict] = Field(
        ..., description="Labelled snapshots: {features, label, id?}"
    )
    candidate: RuleSetPayload
    baseline: Optional[RuleSetPayload] = None


class ShadowRequest(BaseModel):
    records: List[dict] = Field(
        ..., description="Feature snapshots: {features, id?}"
    )
    shadow: RuleSetPayload
    active: Optional[RuleSetPayload] = None


def _case_dict(case) -> dict:
    return {
        "id": case.id,
        "transaction_id": case.transaction_id,
        "prediction_id": case.prediction_id,
        "fraud_probability": case.fraud_probability,
        "model_version": case.model_version,
        "status": case.status,
        "priority": case.priority,
        "assigned_to": case.assigned_to,
        "resolution_note": case.resolution_note,
        "created_at": case.created_at.isoformat() if case.created_at else None,
        "decided_at": case.decided_at.isoformat() if case.decided_at else None,
    }


# -- endpoints ---------------------------------------------------------------
@router.post("/")
async def create_case(payload: CreateCaseRequest, db: Session = Depends(get_db)):
    """Open a review case for an existing transaction."""
    transaction = (
        db.query(Transaction).filter(Transaction.id == payload.transaction_id).first()
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    prediction = (
        db.query(Prediction)
        .filter(Prediction.transaction_id == transaction.id)
        .first()
    )
    case = CaseService.create_case(db, transaction, prediction, analyst=payload.analyst)
    return _case_dict(case)


@router.get("/summary")
async def queue_summary(db: Session = Depends(get_db)):
    return CaseService.queue_summary(db)


@router.get("/")
async def list_cases(
    status: Optional[str] = None,
    assigned_to: Optional[str] = None,
    open_only: bool = False,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    cases = CaseService.list_cases(
        db, status=status, assigned_to=assigned_to, open_only=open_only, limit=limit
    )
    return [_case_dict(c) for c in cases]


@router.get("/{case_id}")
async def get_case(case_id: str, db: Session = Depends(get_db)):
    case = CaseService.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    result = _case_dict(case)
    result["audit_log"] = [
        {
            "action": a.action,
            "analyst": a.analyst,
            "note": a.note,
            "from_status": a.from_status,
            "to_status": a.to_status,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in CaseService.audit_log(db, case)
    ]
    return result


@router.post("/{case_id}/assign")
async def assign_case(case_id: str, payload: AssignRequest, db: Session = Depends(get_db)):
    case = CaseService.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    try:
        case = CaseService.assign(db, case, payload.analyst)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _case_dict(case)


@router.post("/{case_id}/decide")
async def decide_case(case_id: str, payload: DecideRequest, db: Session = Depends(get_db)):
    case = CaseService.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    try:
        case = CaseService.decide(db, case, payload.decision, payload.analyst, payload.note)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _case_dict(case)


@router.post("/sandbox/replay")
async def sandbox_replay(payload: SandboxRequest):
    """Replay labelled history: candidate rule set vs baseline.

    Placed after the ``/{case_id}`` routes' definitions but matched
    first by FastAPI for the literal ``sandbox`` segment.
    """
    try:
        records = records_from_snapshots(payload.records)
        candidate = RuleSet.from_dict(payload.candidate.model_dump())
        if payload.baseline is not None:
            baseline = RuleSet.from_dict(payload.baseline.model_dump())
            return compare_rulesets(records, baseline, candidate)
        return {
            "baseline": replay(records, default_ruleset()).to_dict(),
            "candidate": replay(records, candidate).to_dict(),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/shadow/evaluate")
async def shadow_evaluate(payload: ShadowRequest):
    """Run a candidate rule set in shadow mode over feature snapshots.

    Every snapshot is scored by both sets. The response's ``decisions``
    are the ACTIVE set's (the only operative ones); the shadow set's
    would-be outcomes appear only in the comparison report --
    agreement rate, would-block / would-miss deltas, and per-rule fire
    deltas. Nothing is activated or persisted by this endpoint.
    """
    try:
        active = (
            RuleSet.from_dict(payload.active.model_dump())
            if payload.active is not None
            else default_ruleset()
        )
        shadow = RuleSet.from_dict(payload.shadow.model_dump())
        evaluator = ShadowRuleEvaluator(active=active, shadow=shadow)
        decisions = []
        for snap in payload.records:
            features = {k: float(v) for k, v in dict(snap["features"]).items()}
            score, _ = evaluator.evaluate(features)
            record = evaluator.records[-1]
            decisions.append(
                {
                    "id": str(snap.get("id", "")),
                    "score": round(score, 4),
                    "is_alert": record.active_alert,
                    "shadow_score": round(record.shadow_score, 4),
                    "shadow_would_alert": record.shadow_alert,
                }
            )
        return {
            "active_ruleset": active.name,
            "shadow_ruleset": shadow.name,
            "decisions": decisions,
            "comparison": evaluator.comparison_report().to_dict(),
        }
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/feedback/report")
async def feedback_report(
    current_threshold: float = 0.5,
    db: Session = Depends(get_db),
):
    """Threshold-recalibration report from analyst-decided cases.

    Blocked cases are confirmed fraud, approved cases confirmed legit;
    the sweep prices candidate thresholds on those outcomes. Report
    only -- this endpoint changes no threshold (``applied`` is always
    false in the payload, by construction).
    """
    examples = collect_labeled_cases(db)
    if not examples:
        raise HTTPException(
            status_code=409,
            detail="No decided cases yet: the feedback loop needs analyst outcomes",
        )
    return recalibration_report(examples, current_threshold=current_threshold)
