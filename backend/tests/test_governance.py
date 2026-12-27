"""Tests for the evaluation harness, promotion gate, and shadow scoring."""
import numpy as np
import pytest

from app.governance.evaluation import EvaluationHarness
from app.governance.metrics import ModelMetrics, compute_metrics
from app.governance.registry import ModelRegistry
from app.governance.shadow import ShadowScorer

rng = np.random.default_rng(3)


def synthetic(n=4000, seed=3):
    """Two-feature problem: fraud probability rises with x0 and falls with x1."""
    r = np.random.default_rng(seed)
    X = r.normal(0, 1, (n, 2))
    logit = 1.6 * X[:, 0] - 1.2 * X[:, 1] - 2.6
    p = 1 / (1 + np.exp(-logit))
    y = (r.random(n) < p).astype(int)
    return X, y, p


def good_scorer(X):
    return 1 / (1 + np.exp(-(1.6 * X[:, 0] - 1.2 * X[:, 1] - 2.6)))


def degraded_scorer(X):
    """Same signal with heavy noise: materially worse ranking."""
    noise = np.random.default_rng(9).normal(0, 2.5, len(X))
    return 1 / (1 + np.exp(-(1.6 * X[:, 0] - 1.2 * X[:, 1] - 2.6 + noise)))


def metrics(pr_auc, roc_auc=0.97, precision=0.79, recall=0.75, f1=0.77):
    return ModelMetrics(
        pr_auc=pr_auc, roc_auc=roc_auc, precision=precision, recall=recall,
        f1=f1, threshold=0.8, tp=74, fp=20, tn=56844, fn=24,
        n_samples=56962, n_positive=98,
    )


def test_compute_metrics_perfect_scorer():
    y = [0, 0, 1, 1, 0, 1]
    s = [0.01, 0.02, 0.9, 0.8, 0.1, 0.95]
    m = compute_metrics(y, s, threshold=0.5)
    assert m.pr_auc == 1.0 and m.precision == 1.0 and m.recall == 1.0
    assert (m.tp, m.fp, m.tn, m.fn) == (3, 0, 3, 0)


def test_compute_metrics_rejects_single_class():
    with pytest.raises(ValueError):
        compute_metrics([0, 0, 0], [0.1, 0.2, 0.3])


def test_harness_evaluates_scorer(tmp_path):
    X, y, _ = synthetic()
    harness = EvaluationHarness(ModelRegistry(tmp_path))
    m = harness.evaluate(good_scorer, X, y)
    assert m.pr_auc > 0.5
    assert m.n_samples == len(y)


def test_promotion_allowed_when_challenger_better(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(0.70), dataset="ulb-test")
    reg.promote("v1")
    reg.register("v2", "b.pkl", metrics(0.78, recall=0.80), dataset="ulb-test")
    decision = EvaluationHarness(reg).decide_promotion("v2")
    assert decision.allowed
    assert decision.deltas["pr_auc"] > 0


def test_promotion_blocked_on_pr_auc_regression(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(0.70), dataset="ulb-test")
    reg.promote("v1")
    reg.register("v2", "b.pkl", metrics(0.60), dataset="ulb-test")  # -0.10 PR-AUC
    harness = EvaluationHarness(reg)
    decision = harness.decide_promotion("v2")
    assert not decision.allowed
    assert any("pr_auc" in r for r in decision.reasons)
    # promote_if_allowed must record the rejection, not promote.
    harness.promote_if_allowed("v2")
    assert reg.get("v2").status == "rejected"
    assert reg.champion().version == "v1"


def test_promotion_blocked_on_recall_regression_even_if_pr_auc_up(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(0.70, recall=0.75), dataset="ulb-test")
    reg.promote("v1")
    reg.register("v2", "b.pkl", metrics(0.85, recall=0.60), dataset="ulb-test")
    decision = EvaluationHarness(reg).decide_promotion("v2")
    assert not decision.allowed
    assert any("recall" in r for r in decision.reasons)


def test_promotion_refuses_cross_dataset_comparison(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(0.70), dataset="ulb-test")
    reg.promote("v1")
    reg.register("v2", "b.pkl", metrics(0.99), dataset="some-other-data")
    decision = EvaluationHarness(reg).decide_promotion("v2")
    assert not decision.allowed
    assert any("different datasets" in r for r in decision.reasons)


def test_promotion_unopposed_without_champion(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(0.70), dataset="ulb-test")
    decision = EvaluationHarness(reg).promote_if_allowed("v1")
    assert decision.allowed
    assert reg.champion().version == "v1"


def test_full_flow_with_real_scorers(tmp_path):
    """Champion trained on the true signal; noisy challenger must be blocked."""
    X, y, _ = synthetic()
    reg = ModelRegistry(tmp_path)
    harness = EvaluationHarness(reg)
    reg.register("champion-1", "a.pkl", dataset="synthetic")
    champ_metrics = harness.evaluate_registered("champion-1", good_scorer, X, y, "synthetic")
    reg.promote("champion-1")
    reg.register("challenger-1", "b.pkl", dataset="synthetic")
    chal_metrics = harness.evaluate_registered("challenger-1", degraded_scorer, X, y, "synthetic")
    assert chal_metrics.pr_auc < champ_metrics.pr_auc - 0.01
    decision = harness.promote_if_allowed("challenger-1")
    assert not decision.allowed
    assert reg.champion().version == "champion-1"


def test_shadow_scorer_returns_champion_and_logs_both():
    shadow = ShadowScorer(
        champion=lambda x: 0.9,
        challenger=lambda x: 0.1,
    )
    returned = shadow.score(np.zeros(2))
    assert returned == 0.9  # the challenger never decides
    comp = shadow.comparison()
    assert comp.n == 1
    assert comp.champion_only == 1
    assert comp.disagreement_rate == 1.0


def test_shadow_comparison_matrix_and_labeled_eval():
    champ_scores = iter([0.9, 0.8, 0.2, 0.1])
    chal_scores = iter([0.85, 0.3, 0.7, 0.05])
    shadow = ShadowScorer(
        champion=lambda x: next(champ_scores),
        challenger=lambda x: next(chal_scores),
    )
    for _ in range(4):
        shadow.score(np.zeros(1))
    comp = shadow.comparison()
    assert comp.both_flag == 1       # row 0
    assert comp.champion_only == 1   # row 1
    assert comp.challenger_only == 1  # row 2
    assert comp.both_clear == 1      # row 3
    shadow.attach_labels([1, 1, 0, 0])
    results = shadow.evaluate_labeled()
    assert results["champion"].recall == 1.0
    assert results["challenger"].recall == 0.5
