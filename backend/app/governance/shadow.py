"""Champion/challenger shadow scoring.

Shadow mode is how a challenger earns trust on real traffic without
being allowed to hurt anyone: every event is scored by both models, the
champion's decision is the one the system acts on, and the challenger's
would-be decisions are logged for comparison.

The comparison answers the questions a promotion review actually asks:

- How often would the challenger have flagged what the champion cleared
  (and vice versa)? -- the disagreement matrix.
- When labels arrive later, which model was right on the disagreements?
  -- :meth:`ShadowScorer.evaluate_labeled` computes both models' metrics
  over the shadow window.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

from app.governance.metrics import ModelMetrics, compute_metrics

ScoreFn = Callable[[np.ndarray], float]


@dataclass
class ShadowRecord:
    champion_score: float
    challenger_score: float
    champion_flag: bool
    challenger_flag: bool
    label: Optional[int] = None

    @property
    def agrees(self) -> bool:
        return self.champion_flag == self.challenger_flag


@dataclass
class ShadowComparison:
    n: int
    both_flag: int
    both_clear: int
    champion_only: int  # champion flagged, challenger cleared
    challenger_only: int  # challenger flagged, champion cleared
    mean_abs_score_gap: float

    @property
    def disagreement_rate(self) -> float:
        return (self.champion_only + self.challenger_only) / self.n if self.n else 0.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "n": self.n,
            "both_flag": self.both_flag,
            "both_clear": self.both_clear,
            "champion_only": self.champion_only,
            "challenger_only": self.challenger_only,
            "disagreement_rate": round(self.disagreement_rate, 4),
            "mean_abs_score_gap": round(self.mean_abs_score_gap, 4),
        }


@dataclass
class ShadowScorer:
    """Scores each feature row with champion and challenger, logs both.

    The challenger's output is *never* returned as the decision; callers
    get the champion's score and use :meth:`comparison` /
    :meth:`evaluate_labeled` offline.
    """

    champion: ScoreFn
    challenger: ScoreFn
    threshold: float = 0.5
    records: List[ShadowRecord] = field(default_factory=list)

    def score(self, features: np.ndarray) -> float:
        """Score one row; returns the CHAMPION's probability."""
        champion_score = float(self.champion(features))
        challenger_score = float(self.challenger(features))
        self.records.append(
            ShadowRecord(
                champion_score=champion_score,
                challenger_score=challenger_score,
                champion_flag=champion_score >= self.threshold,
                challenger_flag=challenger_score >= self.threshold,
            )
        )
        return champion_score

    def attach_labels(self, labels: Sequence[int]) -> None:
        """Attach ground-truth labels as they arrive (chargebacks, reviews)."""
        if len(labels) != len(self.records):
            raise ValueError("label count must match shadow record count")
        for record, label in zip(self.records, labels):
            record.label = int(label)

    def comparison(self) -> ShadowComparison:
        n = len(self.records)
        gaps = [abs(r.champion_score - r.challenger_score) for r in self.records]
        return ShadowComparison(
            n=n,
            both_flag=sum(1 for r in self.records if r.champion_flag and r.challenger_flag),
            both_clear=sum(1 for r in self.records if not r.champion_flag and not r.challenger_flag),
            champion_only=sum(1 for r in self.records if r.champion_flag and not r.challenger_flag),
            challenger_only=sum(1 for r in self.records if r.challenger_flag and not r.champion_flag),
            mean_abs_score_gap=float(np.mean(gaps)) if gaps else 0.0,
        )

    def evaluate_labeled(self) -> Dict[str, ModelMetrics]:
        """Both models' metrics over the labelled shadow window."""
        labelled = [r for r in self.records if r.label is not None]
        if len(labelled) < 2 or len({r.label for r in labelled}) < 2:
            raise ValueError("need labelled records of both classes to evaluate")
        y = [r.label for r in labelled]  # type: ignore[misc]
        return {
            "champion": compute_metrics(y, [r.champion_score for r in labelled], self.threshold),
            "challenger": compute_metrics(y, [r.challenger_score for r in labelled], self.threshold),
        }
