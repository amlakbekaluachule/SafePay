"""PSI / KS drift statistics and the drift monitor."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Sequence

import numpy as np

_EPS = 1e-4  # proportion floor so empty bins contribute 0 rather than log(0)


def _bin_proportions(reference: np.ndarray, values: np.ndarray, bins: int) -> np.ndarray:
    """Proportions of ``values`` in quantile bins defined by ``reference``."""
    quantiles = np.linspace(0, 100, bins + 1)
    edges = np.unique(np.percentile(reference, quantiles))
    if len(edges) < 3:
        # Constant (or near-constant) reference: a median split alone cannot
        # see the feature move, so use a narrow band around the constant --
        # values inside the band match the reference, anything outside is a
        # genuine change for a feature that never used to vary.
        m = float(np.median(reference))
        delta = 1e-6 * max(1.0, abs(m))
        edges = np.array([-np.inf, m - delta, m + delta, np.inf])
    else:
        edges[0] = -np.inf
        edges[-1] = np.inf
    counts, _ = np.histogram(values, bins=edges)
    return counts / max(len(values), 1)


def population_stability_index(
    reference: Sequence[float], current: Sequence[float], bins: int = 10
) -> float:
    """Population Stability Index between a reference and current sample.

    Bins are the reference sample's deciles (so the expected proportion is
    ~1/bins everywhere by construction). PSI sums
    ``(actual - expected) * ln(actual / expected)`` over bins; the usual
    reading is < 0.1 no meaningful shift, 0.1-0.25 moderate shift,
    > 0.25 significant shift.
    """
    ref = np.asarray(reference, dtype=float)
    cur = np.asarray(current, dtype=float)
    if len(ref) == 0 or len(cur) == 0:
        raise ValueError("PSI needs non-empty reference and current samples")
    expected = _bin_proportions(ref, ref, bins)
    actual = _bin_proportions(ref, cur, bins)
    expected = np.clip(expected, _EPS, None)
    actual = np.clip(actual, _EPS, None)
    return float(np.sum((actual - expected) * np.log(actual / expected)))


def _kolmogorov_sf(lam: float) -> float:
    """Survival function of the Kolmogorov distribution (asymptotic KS p)."""
    if lam <= 0:
        return 1.0
    terms = []
    for k in range(1, 101):
        terms.append((1 if k % 2 == 1 else -1) * math.exp(-2.0 * (k * lam) ** 2))
    return float(min(max(2.0 * sum(terms), 0.0), 1.0))


def kolmogorov_smirnov(
    reference: Sequence[float], current: Sequence[float]
) -> "tuple[float, float]":
    """Two-sample Kolmogorov-Smirnov test: returns (D statistic, p-value).

    D is the largest vertical gap between the two empirical CDFs. The
    p-value uses the standard asymptotic Kolmogorov distribution with the
    usual effective-sample-size correction; it is accurate enough for
    monitoring (where the decision is a threshold, not a publication).
    """
    ref = np.sort(np.asarray(reference, dtype=float))
    cur = np.sort(np.asarray(current, dtype=float))
    if len(ref) == 0 or len(cur) == 0:
        raise ValueError("KS needs non-empty reference and current samples")
    pooled = np.sort(np.concatenate([ref, cur]))
    cdf_ref = np.searchsorted(ref, pooled, side="right") / len(ref)
    cdf_cur = np.searchsorted(cur, pooled, side="right") / len(cur)
    d = float(np.max(np.abs(cdf_ref - cdf_cur)))
    n_eff = (len(ref) * len(cur)) / (len(ref) + len(cur))
    lam = (math.sqrt(n_eff) + 0.12 + 0.11 / math.sqrt(n_eff)) * d
    return d, _kolmogorov_sf(lam)


@dataclass(frozen=True)
class DriftThresholds:
    """Grading thresholds for drift reports.

    PSI bands are the conventional credit-risk bands. The KS leg requires
    *both* a material effect size (D) and significance, so a huge sample
    cannot alert on a trivially small but "significant" shift.
    """

    psi_warn: float = 0.10
    psi_alert: float = 0.25
    ks_d_warn: float = 0.05
    ks_d_alert: float = 0.10
    ks_p_value: float = 0.01


@dataclass
class FeatureDrift:
    feature: str
    psi: float
    ks_statistic: float
    ks_p_value: float
    reference_mean: float
    current_mean: float
    status: str  # "ok" | "warn" | "alert"

    def to_dict(self) -> Dict[str, object]:
        return {
            "feature": self.feature,
            "psi": round(self.psi, 4),
            "ks_statistic": round(self.ks_statistic, 4),
            "ks_p_value": round(self.ks_p_value, 4),
            "reference_mean": round(self.reference_mean, 4),
            "current_mean": round(self.current_mean, 4),
            "status": self.status,
        }


_STATUS_RANK = {"ok": 0, "warn": 1, "alert": 2}


@dataclass
class DriftReport:
    features: List[FeatureDrift]
    thresholds: DriftThresholds = field(default_factory=DriftThresholds)

    @property
    def status(self) -> str:
        """Worst per-feature status: one alerting feature alerts the report."""
        if not self.features:
            return "ok"
        return max((f.status for f in self.features), key=_STATUS_RANK.__getitem__)

    def alerts(self) -> List[FeatureDrift]:
        return [f for f in self.features if f.status == "alert"]

    def to_dict(self) -> Dict[str, object]:
        return {
            "status": self.status,
            "features": [f.to_dict() for f in self.features],
            "alert_features": [f.feature for f in self.alerts()],
        }


class DriftMonitor:
    """Compares a fixed reference window against current traffic windows.

    Construct with reference samples per feature (typically the model's
    validation window, or yesterday's traffic), then call :meth:`check`
    with each new window. The monitor is stateless between checks, so any
    scheduler can drive it.
    """

    def __init__(
        self,
        reference: Mapping[str, Sequence[float]],
        thresholds: DriftThresholds | None = None,
        bins: int = 10,
    ) -> None:
        if not reference:
            raise ValueError("reference window must contain at least one feature")
        self._reference = {k: np.asarray(v, dtype=float) for k, v in reference.items()}
        self.thresholds = thresholds or DriftThresholds()
        self.bins = bins

    @property
    def features(self) -> List[str]:
        return sorted(self._reference)

    def check(self, current: Mapping[str, Sequence[float]]) -> DriftReport:
        """Grade every reference feature against the current window.

        Features missing from the current window raise KeyError: silently
        skipping a feature would turn a broken upstream pipeline (the most
        important drift of all) into a green report.
        """
        results: List[FeatureDrift] = []
        for name in self.features:
            if name not in current:
                raise KeyError(f"current window is missing feature {name!r}")
            ref = self._reference[name]
            cur = np.asarray(current[name], dtype=float)
            psi = population_stability_index(ref, cur, bins=self.bins)
            d, p = kolmogorov_smirnov(ref, cur)
            results.append(
                FeatureDrift(
                    feature=name,
                    psi=psi,
                    ks_statistic=d,
                    ks_p_value=p,
                    reference_mean=float(np.mean(ref)),
                    current_mean=float(np.mean(cur)),
                    status=self._grade(psi, d, p),
                )
            )
        return DriftReport(features=results, thresholds=self.thresholds)

    def _grade(self, psi: float, ks_d: float, ks_p: float) -> str:
        t = self.thresholds
        significant = ks_p < t.ks_p_value
        if psi >= t.psi_alert or (significant and ks_d >= t.ks_d_alert):
            return "alert"
        if psi >= t.psi_warn or (significant and ks_d >= t.ks_d_warn):
            return "warn"
        return "ok"
