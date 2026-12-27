"""Metric computation shared by training, evaluation and promotion gates.

One implementation, used everywhere: a metric that is computed one way in
the training notebook and another way in the promotion gate is a governance
bug waiting to happen.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Sequence

import numpy as np
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)


@dataclass
class ModelMetrics:
    """The metric set every SafePay model version is judged on."""

    pr_auc: float
    roc_auc: float
    precision: float
    recall: float
    f1: float
    threshold: float
    tp: int
    fp: int
    tn: int
    fn: int
    n_samples: int
    n_positive: int

    @property
    def flagged(self) -> int:
        return self.tp + self.fp

    def to_dict(self) -> Dict[str, float]:
        return {
            "pr_auc": round(self.pr_auc, 4),
            "roc_auc": round(self.roc_auc, 4),
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
            "threshold": self.threshold,
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "n_samples": self.n_samples,
            "n_positive": self.n_positive,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, float]) -> "ModelMetrics":
        return cls(
            pr_auc=float(data["pr_auc"]),
            roc_auc=float(data["roc_auc"]),
            precision=float(data["precision"]),
            recall=float(data["recall"]),
            f1=float(data["f1"]),
            threshold=float(data["threshold"]),
            tp=int(data["tp"]),
            fp=int(data["fp"]),
            tn=int(data["tn"]),
            fn=int(data["fn"]),
            n_samples=int(data["n_samples"]),
            n_positive=int(data["n_positive"]),
        )


def compute_metrics(
    y_true: Sequence[int],
    y_score: Sequence[float],
    threshold: float = 0.5,
) -> ModelMetrics:
    """Compute the standard metric set at an operating threshold.

    PR-AUC (average precision) is the headline metric: at a 0.17% fraud
    rate ROC-AUC flatters almost any model, while PR-AUC prices the
    false-positive cost of the alert queue directly.
    """
    y = np.asarray(y_true, dtype=int)
    s = np.asarray(y_score, dtype=float)
    if len(y) == 0:
        raise ValueError("cannot score an empty evaluation set")
    if len(np.unique(y)) < 2:
        raise ValueError("evaluation set must contain both classes")
    y_pred = (s >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y, y_pred, labels=[0, 1]).ravel()
    return ModelMetrics(
        pr_auc=float(average_precision_score(y, s)),
        roc_auc=float(roc_auc_score(y, s)),
        precision=float(precision_score(y, y_pred, zero_division=0)),
        recall=float(recall_score(y, y_pred, zero_division=0)),
        f1=float(f1_score(y, y_pred, zero_division=0)),
        threshold=float(threshold),
        tp=int(tp),
        fp=int(fp),
        tn=int(tn),
        fn=int(fn),
        n_samples=int(len(y)),
        n_positive=int(y.sum()),
    )
