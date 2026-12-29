"""Analyst feedback loop: case outcomes become a threshold report.

Analysts close the loop every time they decide a case: *block* means
"yes, this was fraud", *approve* means "no, this was legitimate". Those
decisions are ground truth the system already owns -- each case carries
the fraud probability that was snapshotted when it was opened -- so the
feedback loop needs no new labelling effort:

- :func:`collect_labeled_cases` turns decided cases into
  (score, label) pairs. Escalated and still-open cases are excluded:
  an escalation is a question, not an answer.
- :func:`threshold_sweep` prices a grid of candidate thresholds on
  those pairs: precision / recall / F1 and the full confusion counts at
  each one, computed directly (no sklearn) so the report also works on
  the small, single-class-leaning samples a young queue produces.
- :func:`recalibration_report` puts the current threshold's measured
  performance next to the sweep and names the candidate with the best
  F1, with the tradeoff stated in counts (how many more frauds caught,
  how many more good customers flagged) rather than adjectives.

The report is deliberately *all* this module does. It never writes a
threshold anywhere: applying the recommendation is a separate human
decision, taken with the report in hand, exactly like rule activation
in the sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

from sqlalchemy.orm import Session

from app.models.review_case import ReviewCase

#: Case status -> ground-truth label. Only terminal analyst decisions
#: count; "escalated" is deliberately absent (it is not an outcome).
LABEL_BY_STATUS = {"blocked": 1, "approved": 0}

#: Default candidate grid: the operating range a review threshold for
#: this scorer realistically lives in.
DEFAULT_CANDIDATES = (0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9)


@dataclass(frozen=True)
class LabeledExample:
    """One decided case: the score it was opened with, and the outcome."""

    score: float
    label: int  # 1 = confirmed fraud (blocked), 0 = confirmed legit (approved)
    case_id: str = ""


@dataclass
class ThresholdRow:
    """Measured performance of one candidate threshold on labelled data."""

    threshold: float
    tp: int
    fp: int
    tn: int
    fn: int

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "threshold": self.threshold,
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
        }


def collect_labeled_cases(db: Session) -> List[LabeledExample]:
    """Decided cases as (score, label) pairs, oldest decision first.

    The score is the case's snapshotted ``fraud_probability`` -- the
    number the analyst actually saw -- not a rescore under today's
    model, so the sweep measures the threshold that was really in force.
    """
    cases = (
        db.query(ReviewCase)
        .filter(ReviewCase.status.in_(list(LABEL_BY_STATUS)))
        .all()
    )
    examples = [
        LabeledExample(
            score=case.fraud_probability,
            label=LABEL_BY_STATUS[case.status],
            case_id=case.id,
        )
        for case in cases
    ]
    examples.sort(key=lambda e: e.score)
    return examples


def threshold_sweep(
    examples: Sequence[LabeledExample],
    candidates: Sequence[float] = DEFAULT_CANDIDATES,
) -> List[ThresholdRow]:
    """Precision/recall at each candidate threshold on labelled data."""
    rows: List[ThresholdRow] = []
    for threshold in candidates:
        tp = fp = tn = fn = 0
        for ex in examples:
            flagged = ex.score >= threshold
            if flagged and ex.label == 1:
                tp += 1
            elif flagged:
                fp += 1
            elif ex.label == 1:
                fn += 1
            else:
                tn += 1
        rows.append(ThresholdRow(threshold=float(threshold), tp=tp, fp=fp, tn=tn, fn=fn))
    return rows


def recalibration_report(
    examples: Sequence[LabeledExample],
    current_threshold: float = 0.5,
    candidates: Sequence[float] = DEFAULT_CANDIDATES,
) -> Dict[str, object]:
    """The full feedback report: current performance, sweep, recommendation.

    The recommendation maximises F1 over the grid; ties break toward
    the *higher* threshold (same F1, fewer false alerts). The report
    states the tradeoff in counts against the current threshold and
    carries an explicit ``applied: False`` -- nothing in this module
    changes any live threshold.
    """
    if not examples:
        raise ValueError("no labelled cases yet: the feedback loop needs decided cases")
    grid = sorted({float(c) for c in candidates} | {float(current_threshold)})
    rows = threshold_sweep(examples, grid)
    current = next(r for r in rows if r.threshold == float(current_threshold))
    recommended = max(rows, key=lambda r: (r.f1, r.threshold))
    n_fraud = sum(1 for e in examples if e.label == 1)
    return {
        "n": len(examples),
        "n_confirmed_fraud": n_fraud,
        "n_confirmed_legit": len(examples) - n_fraud,
        "current_threshold": float(current_threshold),
        "current": current.to_dict(),
        "sweep": [r.to_dict() for r in rows],
        "recommended_threshold": recommended.threshold,
        "recommended": recommended.to_dict(),
        "tradeoff_vs_current": {
            "extra_fraud_caught": recommended.tp - current.tp,
            "extra_false_alerts": recommended.fp - current.fp,
            "precision_delta": round(recommended.precision - current.precision, 4),
            "recall_delta": round(recommended.recall - current.recall, 4),
        },
        "basis": "max F1 over the candidate grid; ties break toward the higher threshold",
        "applied": False,
        "note": (
            "Report only. No threshold was changed; applying the "
            "recommendation is a separate, human decision."
        ),
    }
