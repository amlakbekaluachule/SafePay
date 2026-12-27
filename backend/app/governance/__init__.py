"""Model governance: registry, evaluation harness, promotion gate, shadow scoring.

Shipping a fraud model is easy; *governing* one is the discipline:

- Every model version is registered with the metrics it earned and the
  data it earned them on (:mod:`app.governance.registry`).
- A challenger is evaluated by the same harness, on the same benchmark,
  as the champion it wants to replace (:mod:`app.governance.evaluation`).
- Promotion is blocked automatically when the challenger regresses
  beyond a stated tolerance on any guarded metric -- no "it looked fine
  in the notebook".
- Before (or instead of) promotion, the challenger can score live
  traffic in shadow mode: its decisions are logged and compared with the
  champion's, but never acted on (:mod:`app.governance.shadow`).

The benchmark the harness guards is the published ULB evaluation
(PR-AUC 0.704 / ROC-AUC 0.975 on the stratified held-out split); see
:mod:`app.governance.benchmark`.
"""
from app.governance.metrics import ModelMetrics, compute_metrics
from app.governance.registry import ModelRegistry, ModelVersion
from app.governance.evaluation import EvaluationHarness, PromotionDecision
from app.governance.shadow import ShadowScorer, ShadowComparison

__all__ = [
    "ModelMetrics",
    "compute_metrics",
    "ModelRegistry",
    "ModelVersion",
    "EvaluationHarness",
    "PromotionDecision",
    "ShadowScorer",
    "ShadowComparison",
]
