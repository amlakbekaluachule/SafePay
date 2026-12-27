"""Analyst review case model.

A case is the unit of human work in the fraud pipeline: one flagged
transaction, its model evidence, and the queue state an analyst works
through. Cases are created from predictions (automatically when a score
crosses the review threshold, or manually via the API) and closed by an
analyst decision recorded in :class:`CaseAction`.
"""
import uuid

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base

#: Queue statuses. A case is actionable while open / in_review / escalated.
CASE_STATUSES = ("open", "in_review", "approved", "blocked", "escalated")
OPEN_STATUSES = ("open", "in_review", "escalated")


class ReviewCase(Base):
    """One flagged transaction awaiting (or having received) review."""

    __tablename__ = "review_cases"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    transaction_id = Column(
        String, ForeignKey("transactions.id"), nullable=False, unique=True, index=True
    )
    prediction_id = Column(String, ForeignKey("predictions.id"), nullable=True)

    # Snapshot of the evidence at case creation, so a later model change
    # cannot rewrite why the case was opened.
    fraud_probability = Column(Float, nullable=False)
    model_version = Column(String, nullable=False, default="")

    status = Column(String, nullable=False, default="open", index=True)
    priority = Column(String, nullable=False, default="medium", index=True)  # low|medium|high|critical
    assigned_to = Column(String, nullable=True, index=True)
    resolution_note = Column(String, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    decided_at = Column(DateTime(timezone=True), nullable=True)

    transaction = relationship("Transaction", backref="review_case")
    actions = relationship(
        "CaseAction", back_populates="case", cascade="all, delete-orphan",
        order_by="CaseAction.created_at",
    )

    __table_args__ = (
        Index("idx_case_status_priority", "status", "priority"),
    )


def priority_for(probability: float) -> str:
    """Queue priority from the score that opened the case."""
    if probability >= 0.90:
        return "critical"
    if probability >= 0.75:
        return "high"
    if probability >= 0.50:
        return "medium"
    return "low"
