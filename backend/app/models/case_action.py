"""Case action (decision audit log) model.

Every state change on a review case appends one immutable row here:
who did it, what they did, and the note they left. Rows are never
updated or deleted through the service layer -- the log is the audit
trail a regulator or a dispute review reads, so it must be append-only
by construction, not by convention.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, String
from sqlalchemy.orm import relationship

from app.database import Base

#: Actions an analyst (or the system) can record on a case.
CASE_ACTIONS = ("created", "assigned", "approve", "block", "escalate", "reopen", "note")


class CaseAction(Base):
    """One immutable entry in a case's decision audit log."""

    __tablename__ = "case_actions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    case_id = Column(
        String, ForeignKey("review_cases.id"), nullable=False, index=True
    )
    action = Column(String, nullable=False)
    analyst = Column(String, nullable=False, default="system")
    note = Column(String, nullable=True)
    from_status = Column(String, nullable=True)
    to_status = Column(String, nullable=True)
    # Python-side default (microsecond resolution) rather than the DB
    # server clock: several actions can land within one server second,
    # and the audit trail's ordering must still be exact.
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    case = relationship("ReviewCase", back_populates="actions")
