"""Evaluation harness and the promotion gate.

The harness evaluates any scorer (a callable returning fraud
probabilities) on a labelled dataset and produces the standard metric
set. The promotion gate then compares a challenger's metrics with the
champion's under a *regression tolerance*: the challenger may trade a
little of one metric for another, but it may not silently lose more than
the tolerance on any guarded metric.

Guarded metrics and their default tolerances are absolute differences
(e.g. PR-AUC may drop by at most 0.01). PR-AUC and recall are guarded
tightly because they price missed fraud; precision is guarded because it
prices the analyst queue.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

from app.governance.metrics import ModelMetrics, compute_metrics
from app.governance.registry import ModelRegistry

#: scorer: feature matrix (n, d) -> fraud probabilities (n,)
ScorerFn = Callable[[np.ndarray], Sequence[float]]

#: metric name -> maximum allowed regression (challenger - champion >= -tol)
DEFAULT_TOLERANCES: Dict[str, float] = {
    "pr_auc": 0.01,
    "roc_auc": 0.005,
    "recall": 0.02,
    "precision": 0.03,
    "f1": 0.02,
}


@dataclass
class PromotionDecision:
    allowed: bool
    reasons: List[str] = field(default_factory=list)
    deltas: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return {
            "allowed": self.allowed,
            "reasons": self.reasons,
            "deltas": {k: round(v, 4) for k, v in self.deltas.items()},
        }


class EvaluationHarness:
    """Evaluates scorers and decides promotions against a registry."""

    def __init__(
        self,
        registry: ModelRegistry,
        tolerances: Optional[Dict[str, float]] = None,
        threshold: float = 0.5,
    ) -> None:
        self.registry = registry
        self.tolerances = dict(tolerances or DEFAULT_TOLERANCES)
        self.threshold = threshold

    def evaluate(
        self,
        scorer: ScorerFn,
        X: np.ndarray,
        y: Sequence[int],
        threshold: Optional[float] = None,
    ) -> ModelMetrics:
        """Run ``scorer`` over a labelled set and compute the metric set."""
        scores = np.asarray(scorer(np.asarray(X)), dtype=float)
        if len(scores) != len(y):
            raise ValueError("scorer returned a score count that does not match y")
        return compute_metrics(y, scores, threshold=threshold or self.threshold)

    def evaluate_registered(
        self,
        version: str,
        scorer: ScorerFn,
        X: np.ndarray,
        y: Sequence[int],
        dataset: str = "",
    ) -> ModelMetrics:
        """Evaluate a registered version and attach its metrics."""
        metrics = self.evaluate(scorer, X, y)
        record = self.registry.get(version)
        if dataset:
            record.dataset = dataset
        self.registry.attach_metrics(version, metrics)
        return metrics

    def decide_promotion(
        self,
        challenger_version: str,
        champion_version: Optional[str] = None,
    ) -> PromotionDecision:
        """Compare the challenger's stored metrics with the champion's.

        Both versions must already carry metrics from the same benchmark;
        comparing metrics earned on different datasets is refused rather
        than silently allowed.
        """
        challenger = self.registry.get(challenger_version)
        champion = (
            self.registry.get(champion_version)
            if champion_version
            else self.registry.champion()
        )
        if challenger.metrics is None:
            return PromotionDecision(False, [f"challenger {challenger_version} has no evaluation metrics"])
        if champion is None:
            return PromotionDecision(True, ["no champion registered; promotion is unopposed"])
        if champion.metrics is None:
            return PromotionDecision(False, [f"champion {champion.version} has no evaluation metrics"])
        if champion.dataset != challenger.dataset:
            return PromotionDecision(
                False,
                [
                    "metrics were earned on different datasets "
                    f"({champion.dataset!r} vs {challenger.dataset!r}); refusing to compare"
                ],
            )

        deltas: Dict[str, float] = {}
        reasons: List[str] = []
        for metric, tolerance in self.tolerances.items():
            delta = float(challenger.metrics[metric]) - float(champion.metrics[metric])
            deltas[metric] = delta
            if delta < -tolerance:
                reasons.append(
                    f"{metric} regressed by {abs(delta):.4f} "
                    f"(tolerance {tolerance})"
                )
        if reasons:
            return PromotionDecision(False, reasons, deltas)
        return PromotionDecision(
            True, ["challenger within tolerance on all guarded metrics"], deltas
        )

    def promote_if_allowed(self, challenger_version: str) -> PromotionDecision:
        """Decide, then promote or reject in the registry accordingly."""
        decision = self.decide_promotion(challenger_version)
        if decision.allowed:
            self.registry.promote(challenger_version)
        else:
            self.registry.mark_rejected(
                challenger_version, "; ".join(decision.reasons)
            )
        return decision
