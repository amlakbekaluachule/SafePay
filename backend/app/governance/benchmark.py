"""The ULB benchmark: the fixed yardstick every model version is judged on.

The published SafePay numbers come from ``training/train_public_dataset.py``
on the OpenML 1597 (ULB) credit-card dataset, stratified split:

- PR-AUC 0.704, ROC-AUC 0.975 (held-out test, 56,962 rows, 98 frauds)
- At the validation-chosen threshold 0.8055: precision 0.787, recall 0.755

This module reproduces exactly that evaluation from the saved artifact so
the evaluation harness can re-run it at any time -- for example to verify
that a registry "champion" still earns the numbers it was registered with,
or to score a challenger on the identical split. The split is regenerated
with the same seed and fractions as the training script; nothing here
trains anything.

Scope, stated plainly (as in the training script): this is an offline
benchmark on ULB PCA features. It is not the API's serving model and it is
not what the browser demo runs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Tuple

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

from app.governance.metrics import ModelMetrics, compute_metrics

SEED = 42
TEST_FRACTION = 0.20
VALIDATION_FRACTION_OF_TRAIN = 0.15
PUBLISHED_THRESHOLD = 0.8055047392845154

#: The numbers the benchmark must reproduce (training/results/*.json).
PUBLISHED = {
    "pr_auc": 0.7040,
    "roc_auc": 0.9754,
    "precision_at_published_threshold": 0.7872,
    "recall_at_published_threshold": 0.7551,
}

_BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = _BACKEND_DIR.parent
DEFAULT_DATA_PATH = REPO_ROOT / "data" / "dataset_1597.pq"
DEFAULT_MODEL_PATH = _BACKEND_DIR / "models" / "ulb_fraud_model.pkl"


def load_ulb_test_split(data_path: Path | str = DEFAULT_DATA_PATH) -> Tuple[pd.DataFrame, np.ndarray]:
    """Return (X_test, y_test) for the exact split the published run used.

    The training script split train/test first (stratified, seed 42) and
    carved validation out of the train side, so the test side is fully
    determined by the first split, reproduced here.
    """
    df = pd.read_parquet(data_path)
    df = df.copy()
    df["Amount_log1p"] = np.log1p(df["Amount"])
    feature_cols = [f"V{i}" for i in range(1, 29)] + ["Amount", "Amount_log1p"]
    X = df[feature_cols]
    y = df["Class"].astype(int)
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=TEST_FRACTION, random_state=SEED, stratify=y
    )
    return X_test, np.asarray(y_test)


def load_ulb_model(model_path: Path | str = DEFAULT_MODEL_PATH):
    """Load the saved benchmark artifact (dict with model + features)."""
    import joblib

    artifact = joblib.load(model_path)
    if isinstance(artifact, dict) and "model" in artifact:
        return artifact["model"], list(artifact.get("feature_columns", []))
    return artifact, []


def evaluate_ulb_benchmark(
    model=None,
    data_path: Path | str = DEFAULT_DATA_PATH,
    model_path: Path | str = DEFAULT_MODEL_PATH,
    threshold: float = PUBLISHED_THRESHOLD,
) -> ModelMetrics:
    """Score ``model`` (or the saved artifact) on the published test split."""
    if model is None:
        model, _ = load_ulb_model(model_path)
    X_test, y_test = load_ulb_test_split(data_path)
    scores = model.predict_proba(X_test)[:, 1]
    return compute_metrics(y_test, scores, threshold=threshold)


def check_against_published(metrics: ModelMetrics, tolerance: float = 0.02) -> dict:
    """Compare reproduced metrics with the published numbers."""
    checks = {
        "pr_auc": (metrics.pr_auc, PUBLISHED["pr_auc"]),
        "roc_auc": (metrics.roc_auc, PUBLISHED["roc_auc"]),
        "precision": (metrics.precision, PUBLISHED["precision_at_published_threshold"]),
        "recall": (metrics.recall, PUBLISHED["recall_at_published_threshold"]),
    }
    return {
        name: {
            "reproduced": round(actual, 4),
            "published": expected,
            "within_tolerance": abs(actual - expected) <= tolerance,
        }
        for name, (actual, expected) in checks.items()
    }
