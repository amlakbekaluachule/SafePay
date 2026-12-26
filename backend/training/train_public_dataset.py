"""Train and honestly evaluate a fraud model on public ULB credit-card data.

Dataset: OpenML 1597 ("creditcard", ULB Machine Learning Group) -- the
widely used anonymised European cardholder transactions from September 2013:
284,807 transactions, 492 frauds (~0.172%). Features are PCA components
V1-V28 plus Time (seconds since the first transaction) and Amount; the
target is Class (1 = fraud).

Methodology (the point of this script):
  * The held-out test set is never used for training, early stopping, or
    threshold selection. Early stopping and the operating threshold are
    chosen on a separate validation split carved out of the training data.
  * Two evaluations are reported: a stratified random split and, because
    Time is present, a chronological split (train on the past, test on the
    future) which is the harder, deployment-like setting.
  * Metrics are precision / recall / F1 at stated thresholds plus PR-AUC
    (average precision) and ROC-AUC. With a 0.172% positive rate, accuracy
    is meaningless and is not reported as a headline number.

Important scope note: the V1-V28 PCA features exist only in this dataset.
The SafePay API scores its own transaction schema (amount, velocity,
merchant, ...), so this model is an offline benchmark of the modelling
approach, NOT a drop-in serving model for the API. The browser demo scores
with fixed rules, not with this model. See README.md ("What is real and
what is simulated").

Usage:
    python training/train_public_dataset.py            # downloads if needed
    python training/train_public_dataset.py --data /path/to/dataset_1597.pq

Outputs (dataset and model artifact are gitignored, results are not):
    data/dataset_1597.pq                              (repo root, gitignored)
    backend/models/ulb_fraud_model.pkl                (gitignored)
    backend/training/results/ulb_creditcard_metrics.json
    backend/training/results/ulb_creditcard_metrics.md
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split

OPENML_DATASET_ID = 1597
DATASET_URL = "https://data.openml.org/datasets/0000/1597/dataset_1597.pq"
DATASET_METADATA_URL = "https://www.openml.org/api/v1/json/data/1597"
SEED = 42
TEST_FRACTION = 0.20
VALIDATION_FRACTION_OF_TRAIN = 0.15

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DEFAULT_DATA_PATH = REPO_ROOT / "data" / "dataset_1597.pq"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
MODEL_PATH = BACKEND_DIR / "models" / "ulb_fraud_model.pkl"


def download_dataset(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading OpenML {OPENML_DATASET_ID} from {DATASET_URL} ...")
    tmp = path.with_suffix(".pq.part")
    urllib.request.urlretrieve(DATASET_URL, tmp)  # noqa: S310 - fixed OpenML URL
    tmp.replace(path)
    print(f"Saved to {path} ({path.stat().st_size / 1e6:.1f} MB)")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_dataset(path: Path) -> pd.DataFrame:
    df = pd.read_parquet(path)
    # OpenML parquet may store the target as string/category; normalise.
    target = next((c for c in ("Class", "class", "target") if c in df.columns), None)
    if target is None:
        raise ValueError(f"No target column found; columns are {list(df.columns)}")
    df = df.rename(columns={target: "Class"})
    df["Class"] = pd.to_numeric(df["Class"], errors="raise").astype(int)
    return df


def feature_columns(df: pd.DataFrame) -> list[str]:
    """V1-V28 + Amount (+ derived log Amount). Time is split-only, not a feature."""
    cols = [f"V{i}" for i in range(1, 29) if f"V{i}" in df.columns]
    if "Amount" in df.columns:
        cols.append("Amount")
    if not cols:
        raise ValueError(f"No expected feature columns; columns are {list(df.columns)}")
    return cols


def make_features(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    X = df[cols].astype(float).copy()
    if "Amount" in X.columns:
        X["Amount_log1p"] = np.log1p(X["Amount"].clip(lower=0))
    return X


def build_model(y_train: pd.Series):
    """XGBoost if available, else sklearn HistGradientBoosting (labelled as such)."""
    neg = int((y_train == 0).sum())
    pos = int((y_train == 1).sum())
    try:
        import xgboost as xgb

        model = xgb.XGBClassifier(
            n_estimators=1000,
            learning_rate=0.05,
            max_depth=6,
            subsample=0.8,
            colsample_bytree=0.8,
            min_child_weight=1,
            reg_lambda=1.0,
            scale_pos_weight=neg / max(pos, 1),
            tree_method="hist",
            eval_metric="aucpr",
            early_stopping_rounds=50,
            random_state=SEED,
            n_jobs=0,
        )
        return model, f"XGBoost {xgb.__version__} (XGBClassifier, early stopping on validation PR-AUC)"
    except ImportError:
        from sklearn.ensemble import HistGradientBoostingClassifier

        # No class_weight parameter exists; sample weights are passed in fit.
        model = HistGradientBoostingClassifier(
            max_iter=300,
            learning_rate=0.05,
            max_depth=None,
            max_leaf_nodes=63,
            early_stopping=False,  # fixed budget; test set is never consulted
            random_state=SEED,
        )
        import sklearn

        return model, f"scikit-learn {sklearn.__version__} HistGradientBoostingClassifier (XGBoost unavailable)"


def fit_model(model, X_train, y_train, X_val, y_val):
    if model.__class__.__name__ == "XGBClassifier":
        model.fit(X_train, y_train, eval_set=[(X_val, y_val)], verbose=False)
    else:
        neg = int((y_train == 0).sum())
        pos = int((y_train == 1).sum())
        weights = np.where(y_train == 1, neg / max(pos, 1), 1.0)
        model.fit(X_train, y_train, sample_weight=weights)
    return model


def threshold_metrics(y_true, proba, threshold: float) -> dict:
    pred = (proba >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, pred, labels=[0, 1]).ravel()
    return {
        "threshold": float(threshold),
        "precision": float(precision_score(y_true, pred, zero_division=0)),
        "recall": float(recall_score(y_true, pred, zero_division=0)),
        "f1": float(f1_score(y_true, pred, zero_division=0)),
        "tp": int(tp), "fp": int(fp), "tn": int(tn), "fn": int(fn),
        "flagged": int(tp + fp),
    }


def best_f1_threshold(y_true, proba) -> float:
    """Pick the operating threshold on validation data only."""
    precision, recall, thresholds = precision_recall_curve(y_true, proba)
    if len(thresholds) == 0:
        return 0.5
    p, r = precision[:-1], recall[:-1]
    f1 = np.where((p + r) > 0, 2 * p * r / np.maximum(p + r, 1e-12), 0.0)
    return float(thresholds[int(np.argmax(f1))])


def evaluate_split(name, X_train, y_train, X_val, y_val, X_test, y_test):
    model, model_label = build_model(y_train)
    fit_model(model, X_train, y_train, X_val, y_val)

    val_proba = model.predict_proba(X_val)[:, 1]
    chosen = best_f1_threshold(y_val, val_proba)

    test_proba = model.predict_proba(X_test)[:, 1]
    result = {
        "split": name,
        "model": model_label,
        "train_rows": int(len(y_train)),
        "train_frauds": int(y_train.sum()),
        "validation_rows": int(len(y_val)),
        "validation_frauds": int(y_val.sum()),
        "test_rows": int(len(y_test)),
        "test_frauds": int(y_test.sum()),
        "test_fraud_rate": float(y_test.mean()),
        "pr_auc_average_precision": float(average_precision_score(y_test, test_proba)),
        "roc_auc": float(roc_auc_score(y_test, test_proba)),
        "at_threshold_0_5": threshold_metrics(y_test, test_proba, 0.5),
        "at_validation_chosen_threshold": {
            **threshold_metrics(y_test, test_proba, chosen),
            "chosen_on": "validation split (max F1); test set not used",
            "validation_at_chosen_threshold": threshold_metrics(y_val, val_proba, chosen),
        },
    }
    best_iter = getattr(model, "best_iteration", None)
    if best_iter is not None:
        result["best_iteration_early_stopping"] = int(best_iter)
    return model, result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_PATH,
                        help="Path to the OpenML 1597 parquet (downloaded if missing)")
    parser.add_argument("--no-download", action="store_true",
                        help="Fail instead of downloading a missing dataset")
    args = parser.parse_args()

    if not args.data.exists():
        if args.no_download:
            print(f"Dataset not found at {args.data}", file=sys.stderr)
            return 1
        download_dataset(args.data)

    df = load_dataset(args.data)
    cols = feature_columns(df)
    has_time = "Time" in df.columns
    X = make_features(df, cols)
    y = df["Class"]
    print(f"Rows={len(df)} frauds={int(y.sum())} fraud_rate={y.mean():.4%} "
          f"columns={list(df.columns)} has_time={has_time}")

    evaluations = {}

    # --- Stratified random split: 64% train / 16% validation / 20% test ---
    X_rest, X_test, y_rest, y_test = train_test_split(
        X, y, test_size=TEST_FRACTION, random_state=SEED, stratify=y)
    X_train, X_val, y_train, y_val = train_test_split(
        X_rest, y_rest, test_size=VALIDATION_FRACTION_OF_TRAIN,
        random_state=SEED, stratify=y_rest)
    model, evaluations["stratified_random"] = evaluate_split(
        "stratified_random (20% held-out test, seed 42)",
        X_train, y_train, X_val, y_val, X_test, y_test)

    # --- Chronological split: last 20% by Time is the test set ---
    if has_time:
        order = np.argsort(df["Time"].to_numpy(), kind="stable")
        X_sorted, y_sorted = X.iloc[order], y.iloc[order]
        n = len(df)
        test_start = int(n * (1 - TEST_FRACTION))
        val_start = int(test_start * (1 - VALIDATION_FRACTION_OF_TRAIN))
        _, evaluations["chronological_time"] = evaluate_split(
            "chronological_time (last 20% by Time held out; validation is the "
            "preceding slice of the training period)",
            X_sorted.iloc[:val_start], y_sorted.iloc[:val_start],
            X_sorted.iloc[val_start:test_start], y_sorted.iloc[val_start:test_start],
            X_sorted.iloc[test_start:], y_sorted.iloc[test_start:])

    # Persist the stratified-split model as the reference artifact.
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        import joblib
        joblib.dump({"model": model, "feature_columns": list(X.columns)}, MODEL_PATH)
        artifact = str(MODEL_PATH.relative_to(REPO_ROOT))
    except Exception as exc:  # artifact is a convenience, metrics are the deliverable
        artifact = f"not saved ({exc})"

    import sklearn
    results = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataset": {
            "name": "creditcard (ULB Machine Learning Group)",
            "openml_id": OPENML_DATASET_ID,
            "metadata_url": DATASET_METADATA_URL,
            "download_url": DATASET_URL,
            "local_path": str(args.data),
            "sha256": sha256_of(args.data),
            "rows": int(len(df)),
            "frauds": int(y.sum()),
            "fraud_rate": float(y.mean()),
            "columns": list(df.columns),
            "has_time_column": bool(has_time),
            "features_used": list(X.columns),
            "features_excluded": ["Time (used only for the chronological split)"]
            if has_time else [],
        },
        "methodology": {
            "seed": SEED,
            "test_fraction": TEST_FRACTION,
            "validation_fraction_of_train": VALIDATION_FRACTION_OF_TRAIN,
            "test_set_used_for": "final metric reporting only",
            "early_stopping_on": "validation split",
            "threshold_selection_on": "validation split (max F1), plus fixed 0.5",
            "class_imbalance": "scale_pos_weight = negatives/positives in training split",
        },
        "environment": {
            "python": platform.python_version(),
            "scikit_learn": sklearn.__version__,
            "pandas": pd.__version__,
            "numpy": np.__version__,
        },
        "evaluations": evaluations,
        "model_artifact": artifact,
        "scope_note": (
            "Offline benchmark on ULB PCA features (V1-V28). Not a drop-in "
            "serving model for the SafePay API schema, and not what the "
            "browser demo runs (the demo uses fixed rules)."
        ),
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / "ulb_creditcard_metrics.json"
    json_path.write_text(json.dumps(results, indent=2) + "\n")
    md_path = RESULTS_DIR / "ulb_creditcard_metrics.md"
    md_path.write_text(render_markdown(results))

    print(json.dumps(evaluations, indent=2))
    print(f"Wrote {json_path}\nWrote {md_path}\nModel artifact: {artifact}")
    return 0


def _fmt(m: dict) -> str:
    return (f"{m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} | "
            f"{m['tp']} | {m['fp']} | {m['fn']} | {m['tn']}")


def render_markdown(r: dict) -> str:
    d = r["dataset"]
    lines = [
        "# ULB credit-card fraud model — held-out results",
        "",
        f"Generated {r['generated_at_utc']} by `backend/training/train_public_dataset.py`.",
        "",
        f"- Dataset: OpenML {d['openml_id']} ({d['name']}), {d['rows']:,} rows, "
        f"{d['frauds']:,} frauds ({d['fraud_rate']:.3%}). "
        f"Metadata: {d['metadata_url']}",
        f"- Features: {', '.join(d['features_used'])}. "
        + ("Time used only for the chronological split, not as a feature."
           if d["has_time_column"] else "No Time column present."),
        "- The test set is used only for final reporting: early stopping and "
        "threshold choice happen on a validation split inside the training data.",
        "- Scope: offline benchmark on PCA features (V1–V28). This is not the "
        "model the browser demo runs (fixed rules) and not a drop-in serving "
        "model for the API's transaction schema.",
        "",
    ]
    for key, ev in r["evaluations"].items():
        lines += [
            f"## {key}",
            "",
            f"Model: {ev['model']}. Train {ev['train_rows']:,} rows "
            f"({ev['train_frauds']} frauds), validation {ev['validation_rows']:,} "
            f"({ev['validation_frauds']} frauds), held-out test {ev['test_rows']:,} "
            f"({ev['test_frauds']} frauds, {ev['test_fraud_rate']:.3%}).",
            "",
            f"**PR-AUC (average precision): {ev['pr_auc_average_precision']:.4f}** · "
            f"ROC-AUC: {ev['roc_auc']:.4f}",
            "",
            "| Threshold | Precision | Recall | F1 | TP | FP | FN | TN |",
            "|---|---|---|---|---|---|---|---|",
            f"| 0.5000 (fixed) | {_fmt(ev['at_threshold_0_5'])} |",
            f"| {ev['at_validation_chosen_threshold']['threshold']:.4f} "
            f"(chosen on validation, max F1) | "
            f"{_fmt(ev['at_validation_chosen_threshold'])} |",
            "",
        ]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
