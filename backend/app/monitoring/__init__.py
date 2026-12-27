"""Drift monitoring: is live traffic still the traffic the model trained on?

A fraud model is only valid for the distribution it was validated on. Two
things drift in production:

- **Data drift** -- the input features move (a new merchant mix, a
  marketing campaign in a new country, an upstream pipeline bug that
  starts emitting zeros).
- **Concept drift** -- the relationship between features and fraud moves
  (attackers adapt). That one needs labels; this module covers the
  label-free half, which is the half you can monitor continuously.

Two complementary statistics per feature:

- **PSI (Population Stability Index)** -- the industry-standard binned
  divergence between a reference window and current traffic. Sensitive to
  shape changes anywhere in the distribution.
- **Kolmogorov-Smirnov** -- the maximum gap between the two empirical
  CDFs, with an asymptotic p-value. Strong on location shifts, and gives
  a significance statement PSI cannot.

Reports grade every feature ok / warn / alert against documented
thresholds and roll up to the worst status, which is what an on-call
dashboard or a scheduled job should gate on.
"""
from app.monitoring.drift import (
    DriftMonitor,
    DriftReport,
    DriftThresholds,
    FeatureDrift,
    kolmogorov_smirnov,
    population_stability_index,
)

__all__ = [
    "DriftMonitor",
    "DriftReport",
    "DriftThresholds",
    "FeatureDrift",
    "kolmogorov_smirnov",
    "population_stability_index",
]
