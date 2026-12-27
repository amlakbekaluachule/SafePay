"""Reproduction test for the published ULB benchmark numbers.

Skipped automatically when the (gitignored) dataset or model artifact is
not present, e.g. in a fresh clone. When they are present, the harness
must reproduce the published stratified-split numbers within tolerance:
PR-AUC 0.704, ROC-AUC 0.975, precision 0.787 / recall 0.755 at the
validation-chosen threshold.
"""
import pytest

from app.governance.benchmark import (
    DEFAULT_DATA_PATH,
    DEFAULT_MODEL_PATH,
    check_against_published,
    evaluate_ulb_benchmark,
)

pytestmark = pytest.mark.skipif(
    not (DEFAULT_DATA_PATH.exists() and DEFAULT_MODEL_PATH.exists()),
    reason="ULB dataset/model artifact not present (gitignored local files)",
)


def test_ulb_benchmark_reproduces_published_numbers():
    metrics = evaluate_ulb_benchmark()
    report = check_against_published(metrics, tolerance=0.02)
    for name, check in report.items():
        assert check["within_tolerance"], f"{name}: {check}"
    assert metrics.n_samples == 56962
    assert metrics.n_positive == 98
