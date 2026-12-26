# ULB credit-card fraud model — held-out results

Generated 2026-12-26T22:16:25+00:00 by `backend/training/train_public_dataset.py`.

- Dataset: OpenML 1597 (creditcard (ULB Machine Learning Group)), 284,807 rows, 492 frauds (0.173%). Metadata: https://www.openml.org/api/v1/json/data/1597
- Features: V1, V2, V3, V4, V5, V6, V7, V8, V9, V10, V11, V12, V13, V14, V15, V16, V17, V18, V19, V20, V21, V22, V23, V24, V25, V26, V27, V28, Amount, Amount_log1p. Time used only for the chronological split, not as a feature.
- The test set is used only for final reporting: early stopping and threshold choice happen on a validation split inside the training data.
- Scope: offline benchmark on PCA features (V1–V28). This is not the model the browser demo runs (fixed rules) and not a drop-in serving model for the API's transaction schema.

## stratified_random

Model: XGBoost 2.0.3 (XGBClassifier, early stopping on validation PR-AUC). Train 193,668 rows (335 frauds), validation 34,177 (59 frauds), held-out test 56,962 (98 frauds, 0.172%).

**PR-AUC (average precision): 0.7040** · ROC-AUC: 0.9754

| Threshold | Precision | Recall | F1 | TP | FP | FN | TN |
|---|---|---|---|---|---|---|---|
| 0.5000 (fixed) | 0.3602 | 0.8673 | 0.5090 | 85 | 151 | 13 | 56713 |
| 0.8055 (chosen on validation, max F1) | 0.7872 | 0.7551 | 0.7708 | 74 | 20 | 24 | 56844 |

## chronological_time

Model: XGBoost 2.0.3 (XGBClassifier, early stopping on validation PR-AUC). Train 193,668 rows (381 frauds), validation 34,177 (36 frauds), held-out test 56,962 (75 frauds, 0.132%).

**PR-AUC (average precision): 0.7958** · ROC-AUC: 0.9836

| Threshold | Precision | Recall | F1 | TP | FP | FN | TN |
|---|---|---|---|---|---|---|---|
| 0.5000 (fixed) | 0.7403 | 0.7600 | 0.7500 | 57 | 20 | 18 | 56867 |
| 0.8277 (chosen on validation, max F1) | 0.8889 | 0.7467 | 0.8116 | 56 | 7 | 19 | 56880 |
