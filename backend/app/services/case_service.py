"""Review-case queue service.

Owns the case lifecycle: creation (with the evidence snapshot), queue
queries (priority-ordered, filterable), assignment, and analyst
decisions. Every mutation appends a :class:`CaseAction` audit row in the
same transaction as the state change, so the audit log can never
disagree with the case state.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy.orm import Session

from app.models.case_action import CASE_ACTIONS, CaseAction
from app.models.prediction import Prediction
from app.models.review_case import OPEN_STATUSES, ReviewCase, priority_for
from app.models.transaction import Transaction

#: Analyst decisions accepted by the API and the status each one lands in.
DECISIONS = {"approve": "approved", "block": "blocked", "escalate": "escalated"}

#: Terminal statuses: an analyst decision has closed the case. A closed
#: case is the system's record of a human judgement (it feeds the
#: threshold-recalibration report, where blocked = confirmed fraud and
#: approved = confirmed legit), so it must not be silently re-decided
#: or re-assigned afterwards — reopening is a new case, not an edit.
TERMINAL_STATUSES = ("approved", "blocked")

_PRIORITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


class CaseService:
    """Static service layer for the analyst review queue."""

    # -- creation -----------------------------------------------------------
    @staticmethod
    def create_case(
        db: Session,
        transaction: Transaction,
        prediction: Optional[Prediction] = None,
        analyst: str = "system",
    ) -> ReviewCase:
        """Open a case for a transaction (idempotent per transaction)."""
        existing = (
            db.query(ReviewCase)
            .filter(ReviewCase.transaction_id == transaction.id)
            .first()
        )
        if existing:
            return existing
        probability = prediction.fraud_probability if prediction else 0.0
        case = ReviewCase(
            transaction_id=transaction.id,
            prediction_id=prediction.id if prediction else None,
            fraud_probability=probability,
            model_version=prediction.model_version if prediction else "",
            status="open",
            priority=priority_for(probability),
        )
        db.add(case)
        db.flush()
        CaseService._log(db, case, "created", analyst, "case opened")
        db.commit()
        db.refresh(case)
        return case

    @staticmethod
    def maybe_open_case(
        db: Session,
        transaction: Transaction,
        prediction: Prediction,
        review_threshold: float = 0.5,
    ) -> Optional[ReviewCase]:
        """Open a case iff the prediction score crosses the review threshold."""
        if prediction.fraud_probability < review_threshold:
            return None
        return CaseService.create_case(db, transaction, prediction)

    # -- queue ----------------------------------------------------------------
    @staticmethod
    def list_cases(
        db: Session,
        status: Optional[str] = None,
        assigned_to: Optional[str] = None,
        open_only: bool = False,
        limit: int = 100,
    ) -> List[ReviewCase]:
        """Queue listing: highest priority first, oldest first within it."""
        query = db.query(ReviewCase)
        if status:
            query = query.filter(ReviewCase.status == status)
        elif open_only:
            query = query.filter(ReviewCase.status.in_(OPEN_STATUSES))
        if assigned_to:
            query = query.filter(ReviewCase.assigned_to == assigned_to)
        cases = query.all()
        cases.sort(key=lambda c: (_PRIORITY_RANK.get(c.priority, 9), c.created_at))
        return cases[:limit]

    @staticmethod
    def get_case(db: Session, case_id: str) -> Optional[ReviewCase]:
        return db.query(ReviewCase).filter(ReviewCase.id == case_id).first()

    @staticmethod
    def queue_summary(db: Session) -> dict:
        """Counts by status and priority, for queue dashboards."""
        summary: dict = {"by_status": {}, "by_priority": {}, "open_total": 0}
        for case in db.query(ReviewCase).all():
            summary["by_status"][case.status] = summary["by_status"].get(case.status, 0) + 1
            if case.status in OPEN_STATUSES:
                summary["open_total"] += 1
                summary["by_priority"][case.priority] = (
                    summary["by_priority"].get(case.priority, 0) + 1
                )
        return summary

    # -- analyst actions ---------------------------------------------------------
    @staticmethod
    def assign(db: Session, case: ReviewCase, analyst: str) -> ReviewCase:
        """Assign a case to an analyst and move it to in_review."""
        if case.status in TERMINAL_STATUSES:
            raise ValueError(
                f"case is {case.status} (closed) and cannot be assigned"
            )
        previous = case.status
        case.assigned_to = analyst
        if case.status == "open":
            case.status = "in_review"
        CaseService._log(db, case, "assigned", analyst, f"assigned to {analyst}", previous)
        db.commit()
        db.refresh(case)
        return case

    @staticmethod
    def decide(
        db: Session,
        case: ReviewCase,
        decision: str,
        analyst: str,
        note: str = "",
    ) -> ReviewCase:
        """Apply an analyst decision: approve / block / escalate.

        Escalation keeps the case open but raises it to critical priority
        and unassigns it, so it resurfaces at the top of the senior queue
        rather than disappearing into a closed state.
        """
        if decision not in DECISIONS:
            raise ValueError(
                f"unknown decision {decision!r}; expected one of {sorted(DECISIONS)}"
            )
        if case.status in TERMINAL_STATUSES:
            raise ValueError(
                f"case is already {case.status} (closed); "
                "a closed case cannot be re-decided"
            )
        previous = case.status
        case.status = DECISIONS[decision]
        case.resolution_note = note or case.resolution_note
        if decision == "escalate":
            case.priority = "critical"
            case.assigned_to = None
            case.decided_at = None
        else:
            case.decided_at = datetime.now(timezone.utc)
        CaseService._log(db, case, decision, analyst, note, previous)
        db.commit()
        db.refresh(case)
        return case

    # -- audit ---------------------------------------------------------------------
    @staticmethod
    def _log(
        db: Session,
        case: ReviewCase,
        action: str,
        analyst: str,
        note: str = "",
        from_status: Optional[str] = None,
    ) -> CaseAction:
        if action not in CASE_ACTIONS:
            raise ValueError(f"unknown case action {action!r}")
        entry = CaseAction(
            case_id=case.id,
            action=action,
            analyst=analyst,
            note=note or None,
            from_status=from_status,
            to_status=case.status,
        )
        db.add(entry)
        db.flush()
        return entry

    @staticmethod
    def audit_log(db: Session, case: ReviewCase) -> List[CaseAction]:
        """The case's audit entries in recording order."""
        return (
            db.query(CaseAction)
            .filter(CaseAction.case_id == case.id)
            .order_by(CaseAction.created_at, CaseAction.id)
            .all()
        )
