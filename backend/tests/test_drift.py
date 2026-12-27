"""Tests for PSI / KS drift statistics and the drift monitor."""
import numpy as np
import pytest

from app.monitoring.drift import (
    DriftMonitor,
    DriftThresholds,
    kolmogorov_smirnov,
    population_stability_index,
)

rng = np.random.default_rng(42)


def test_psi_of_identical_distribution_is_near_zero():
    ref = rng.normal(0, 1, 5000)
    cur = rng.normal(0, 1, 5000)
    assert population_stability_index(ref, cur) < 0.05


def test_psi_detects_mean_shift():
    ref = rng.normal(0, 1, 5000)
    shifted = rng.normal(1.5, 1, 5000)
    assert population_stability_index(ref, shifted) > 0.25


def test_psi_detects_variance_shift():
    ref = rng.normal(0, 1, 5000)
    wider = rng.normal(0, 3, 5000)
    assert population_stability_index(ref, wider) > 0.1


def test_psi_rejects_empty_samples():
    with pytest.raises(ValueError):
        population_stability_index([], [1.0])
    with pytest.raises(ValueError):
        population_stability_index([1.0], [])


def test_psi_handles_constant_reference():
    ref = np.full(1000, 7.0)
    cur = np.full(1000, 7.0)
    assert population_stability_index(ref, cur) < 0.05
    moved = np.full(1000, 9.0)
    assert population_stability_index(ref, moved) > 0.25


def test_ks_same_distribution_small_d_large_p():
    ref = rng.normal(0, 1, 1000)
    cur = rng.normal(0, 1, 1000)
    d, p = kolmogorov_smirnov(ref, cur)
    assert d < 0.08
    assert p > 0.01


def test_ks_shifted_distribution_large_d_small_p():
    ref = rng.normal(0, 1, 1000)
    cur = rng.normal(2.0, 1, 1000)
    d, p = kolmogorov_smirnov(ref, cur)
    assert d > 0.5
    assert p < 0.001


def test_ks_identical_samples_zero_d():
    x = rng.normal(0, 1, 500)
    d, p = kolmogorov_smirnov(x, x.copy())
    assert d == 0.0
    assert p == 1.0


def test_ks_disjoint_supports_d_is_one():
    d, _ = kolmogorov_smirnov([0.0, 0.1, 0.2], [5.0, 6.0, 7.0])
    assert d == 1.0


def test_monitor_reports_ok_for_stable_traffic():
    reference = {
        "amount": rng.normal(100, 30, 4000),
        "hour": rng.integers(0, 24, 4000).astype(float),
    }
    monitor = DriftMonitor(reference)
    report = monitor.check({
        "amount": rng.normal(100, 30, 4000),
        "hour": rng.integers(0, 24, 4000).astype(float),
    })
    assert report.status == "ok"
    assert report.alerts() == []


def test_monitor_alerts_on_shifted_feature_only():
    reference = {
        "amount": rng.normal(100, 30, 4000),
        "velocity": rng.normal(2, 1, 4000),
    }
    monitor = DriftMonitor(reference)
    report = monitor.check({
        "amount": rng.normal(100, 30, 4000),          # stable
        "velocity": rng.normal(6, 1, 4000),           # burst regime change
    })
    by_name = {f.feature: f for f in report.features}
    assert by_name["velocity"].status == "alert"
    assert by_name["amount"].status == "ok"
    assert report.status == "alert"
    assert report.to_dict()["alert_features"] == ["velocity"]


def test_monitor_missing_feature_raises():
    monitor = DriftMonitor({"amount": [1.0, 2.0, 3.0]})
    with pytest.raises(KeyError):
        monitor.check({"other": [1.0, 2.0]})


def test_monitor_custom_thresholds_change_grading():
    reference = {"x": rng.normal(0, 1, 4000)}
    current = {"x": rng.normal(0.45, 1, 4000)}  # moderate shift
    strict = DriftMonitor(reference, thresholds=DriftThresholds(psi_alert=0.05))
    assert strict.check(current).status == "alert"
    lax = DriftMonitor(reference, thresholds=DriftThresholds(psi_warn=99, psi_alert=100,
                                                             ks_d_warn=99, ks_d_alert=100))
    assert lax.check(current).status == "ok"


def test_report_serialises():
    monitor = DriftMonitor({"x": rng.normal(0, 1, 1000)})
    d = monitor.check({"x": rng.normal(0, 1, 1000)}).to_dict()
    assert d["status"] in ("ok", "warn", "alert")
    assert d["features"][0]["feature"] == "x"
