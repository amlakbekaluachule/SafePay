<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=0:022c22,55:065f46,100:10b981&height=200&section=header&text=%F0%9F%9B%A1%EF%B8%8F%20SafePay&fontSize=48&fontColor=ffffff&animation=fadeIn&fontAlignY=38&desc=Real-Time%20Credit%20Card%20Fraud%20Detection&descAlignY=58&descSize=17" width="100%" alt="SafePay — Real-Time Credit Card Fraud Detection" />

**An auditable, explainable fraud detection system — with honest labels on what is real and what is simulated**<br/>
FastAPI scoring API · XGBoost model benchmarked on public ULB data · Rule-scored browser demo · Analytics dashboard

<br/>

<a href="https://github.com/amlakbekaluachule/SafePay/stargazers"><img src="https://img.shields.io/github/stars/amlakbekaluachule/SafePay?style=for-the-badge&color=10b981&logo=github&logoColor=white&label=Stars" alt="GitHub stars" /></a>
<a href="https://github.com/amlakbekaluachule/SafePay/network/members"><img src="https://img.shields.io/github/forks/amlakbekaluachule/SafePay?style=for-the-badge&color=065f46&logo=github&logoColor=white&label=Forks" alt="GitHub forks" /></a>
<a href="https://github.com/amlakbekaluachule/SafePay/issues"><img src="https://img.shields.io/github/issues/amlakbekaluachule/SafePay?style=for-the-badge&color=022c22&logo=github&logoColor=white&label=Issues" alt="GitHub issues" /></a>

<br/><br/>

<img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python" />
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
<img src="https://img.shields.io/badge/React-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React" />
<img src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="TypeScript" />
<img src="https://img.shields.io/badge/PostgreSQL-316192?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL" />
<img src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker" />
<img src="https://img.shields.io/badge/scikit--learn-F7931E?style=flat-square&logo=scikitlearn&logoColor=white" alt="scikit-learn" />

</div>

---

## 🎮 Live Demo

### **[▶ Try the interactive demo](https://amlakbekaluachule.github.io/SafePay/)**

[![Live Demo](https://img.shields.io/badge/Live_Demo-GitHub_Pages-10b981?style=for-the-badge&logo=github&logoColor=white)](https://amlakbekaluachule.github.io/SafePay/)

A seeded transaction-stream simulator with attack-pattern injection (velocity bursts, impossible travel, amount anomalies, merchant mismatch, card testing), an explainability waterfall per transaction, a fraud-weather map, and a threshold laboratory.

**The demo scores with fixed rules, not XGBoost.** Its JavaScript scorer mirrors the backend's deterministic `RuleBasedScorer` weight-for-weight (amount, night-time, velocity, amount-vs-history, location/merchant changes, missing device/IP). The threshold laboratory therefore measures **those rules on simulated, labelled transactions** — its precision/recall are not the trained model's metrics and say nothing about real-world fraud performance. The trained model's held-out results on real public data are in [Model results](#-model-results-real-public-data) below. The demo can also score through a deployed API if you connect one. Deploy/scaling guide: [docs/SCALING.md](docs/SCALING.md).

---

## ⚡ Why SafePay

Fraud decisions have to be explainable after the fact. SafePay pairs a FastAPI scoring API with per-decision feature contributions and a PostgreSQL audit trail, so a flagged transaction is never just a black-box number — and it is explicit about which parts are a trained model, which are fixed rules, and which are simulation.

| | Feature | What it does |
|---|---|---|
| 🚨 | **Scoring API** | FastAPI endpoint that scores a transaction and records the decision |
| 🔍 | **Explainability** | SHAP values when a trained tree model + SHAP are available; otherwise feature-importance / rule contributions, labelled as such in code |
| 📊 | **Analytics dashboard** | React/TypeScript monitoring for fraud patterns and model behavior |
| 🧾 | **Audit logging** | Predictions recorded in PostgreSQL for review |
| 🧠 | **ML pipeline** | XGBoost trained/evaluated on the public ULB dataset (below); a separate synthetic-data trainer keeps the API schema runnable end to end |
| 🐳 | **Docker deployment** | One command brings up the full stack |

---

## 🔬 Model results (real public data)

[`backend/training/train_public_dataset.py`](backend/training/train_public_dataset.py) trains XGBoost on the ULB credit-card dataset ([OpenML 1597](https://www.openml.org/api/v1/json/data/1597)): **284,807 transactions, 492 frauds (0.172%)**, features V1–V28 (PCA components) + Amount. The dataset is downloaded to a gitignored `data/` directory and is never committed.

Methodology, because it matters more than the headline number:

- The **held-out test set (20%) is used only for final reporting** — never for training, early stopping, or threshold selection. Early stopping (on validation PR-AUC) and the operating threshold (max F1) are chosen on a validation split carved out of the training data.
- Two evaluations: a **stratified random split** and a **chronological split** (the dataset's `Time` column is present, so the last 20% by time is held out — train on the past, test on the future). `Time` is used only for splitting, not as a feature.
- Class imbalance is handled with `scale_pos_weight` = negatives/positives in the training split. Accuracy is not reported: at a 0.172% fraud rate it is meaningless.

Held-out test results (full details, confusion counts, and dataset hash in [`backend/training/results/ulb_creditcard_metrics.md`](backend/training/results/ulb_creditcard_metrics.md) / [`.json`](backend/training/results/ulb_creditcard_metrics.json)):

| Split | Test rows (frauds) | PR-AUC | ROC-AUC | Threshold | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|
| Stratified random | 56,962 (98) | 0.704 | 0.975 | 0.500 (fixed) | 0.360 | 0.867 | 0.509 |
| Stratified random | 56,962 (98) | 0.704 | 0.975 | 0.806 (chosen on validation) | 0.787 | 0.755 | 0.771 |
| Chronological (last 20% by `Time`) | 56,962 (75) | 0.796 | 0.984 | 0.500 (fixed) | 0.740 | 0.760 | 0.750 |
| Chronological (last 20% by `Time`) | 56,962 (75) | 0.796 | 0.984 | 0.828 (chosen on validation) | 0.889 | 0.747 | 0.812 |

Reproduce:

```bash
cd backend
pip install -r requirements.txt -r training/requirements.txt
python training/train_public_dataset.py   # downloads OpenML 1597 if missing
```

**Scope note:** V1–V28 exist only in this dataset, so this model is an offline benchmark of the modelling approach — it is **not** a drop-in serving model for the API's transaction schema (amount, velocity, merchant, …), and it is not what the browser demo runs.

---

## 🧭 What is real and what is simulated

| Part | What it actually is |
|---|---|
| Browser demo (`docs/`) | Simulated transactions scored by **fixed rules** mirroring the backend fallback scorer. Threshold lab = rules vs. simulated labels. |
| ULB XGBoost model | Trained/evaluated on **real public data** (above). Offline benchmark; PCA features don't match the API schema. |
| API serving model | Loads `backend/models/fraud_detector.pkl` if present. [`train_model.py`](backend/training/train_model.py) produces that file from **synthetic** data matching the API schema, so the stack runs end to end — its metrics are not real-world performance. |
| API fallback (no model file) | A synthetic-data dummy RandomForest if scikit-learn is available, otherwise the deterministic rule scorer. The active source is logged at startup (`model_source`: `trained` / `synthetic_dummy` / `rule_based`) and predictions never hard-fail just because no model file exists. |
| Rate limiting | A **single per-IP token bucket** per API process (default 300 requests/minute, burst 60; health probes exempt). It is not tiered by plan/user and not fleet-wide — a gateway or shared counter would be needed for that (see [docs/SCALING.md](docs/SCALING.md)). |

---

## 🧠 Advanced subsystems

Four production-grade subsystems sit behind the API, each with its own test suite (`backend/tests/`):

- **Streaming scoring** (`app/streaming/`) — an event-stream processor with per-card sliding-window velocity features (1m / 10m / 1h / 24h counts and amounts, device/IP/country change signals), an in-process queue with backpressure, and an optional Redis Streams transport (consumer groups, ack-after-scoring). Exposed at `POST /api/v1/stream/events`, with alerts and stats endpoints. The velocity rules layer is transparent — every alert carries the per-signal contributions that fired it. It is a rules layer, not the XGBoost model. The tracker is thread-safe (it is shared between the async worker and the API threadpool) and idempotent on `event_id`, so at-least-once redeliveries never double-count. The rules ledger is *signed*: alongside the risk signals, protective signals (known device, typical amount, steady context — each gated on an established history) subtract weight for behaviour that looks like the cardholder. The API edge rejects far-future timestamps that would poison a card's state, and batch scoring is atomic and capped at 1,000 events.
- **Score explanations** (`app/streaming/explain.py`) — every streaming decision carries a decomposition of its score into per-signal, signed, score-space contributions that sum back to the score itself (asserted by tests across scenarios, not spot-checked). Signals are grouped (velocity / amount / device / context) with analyst labels and factual details; an optional drift report annotates amount signals when the amount distribution is drifting, without ever reweighting. The demo's Stream monitor renders the top contributors in a "Why flagged" panel from the mirrored JS explainer.
- **Device-graph countermeasure** (`app/streaming/device_graph.py`) — per-card rules are structurally blind to attacks sprayed across many cards from one device. A second velocity tracker keyed by device tracks card fan-out, aggregate burst and cross-card spend, and contributes its own signals to the same ledger; when it fires, card-level protective contributions are voided for that decision (their premise — a normal context — has failed). An adversarial test suite (`backend/tests/test_adversarial.py`) pins the original defeat (a 5-card spray maxes at 0.21 per-card vs. the 0.5 alert line), the countermeasure's catch, and the gaps that honestly remain (smurfing and slow-drip rotation stay sub-alert; the suite says why instead of tuning thresholds until travellers alert).
- **Transaction-graph ring detection** (`app/streaming/graph.py`) — velocity rules see rates; a money-mule ring is a *shape*. Transfer events (`transaction_type` transfer/p2p, destination account in `merchant_id`) build a directed account graph; rings are strongly connected components (Tarjan SCC) of at least 3 accounts cycling at least $1,000 in the trailing 24 h window, reported with member accounts, representative cycle paths, total value and value-per-hour at `POST /api/v1/stream/graph/events` / `GET /api/v1/stream/graph/rings`. Purchases never enter the graph, and an acyclic transfer graph — the shape of legitimate payment flow — reports nothing; the tests plant rings of known shape and assert exact recovery. The demo's Stream monitor mirrors the algorithm in JS and can inject a mule ring live.
- **Measured performance** (`backend/scripts/benchmark_stream.py`, [BENCHMARKS.md](BENCHMARKS.md)) — a seeded, reproducible benchmark over the full scoring path. Latest recorded run (50,055 events, this repo's CI-class VM): **9,239 events/s, p50 0.066 ms / p95 0.111 ms / p99 0.177 ms per event**, 0 errors. Re-run the script to reproduce on your machine.
- **Drift monitoring** (`app/monitoring/`) — per-feature PSI and Kolmogorov–Smirnov reports comparing a reference window with current traffic, graded ok / warn / alert at `POST /api/v1/monitoring/drift`. A missing feature fails the check loudly: a broken upstream pipeline must never look like a green report.
- **Model governance** (`app/governance/`) — a versioned model registry (candidate → challenger → champion, exactly one champion), an evaluation harness, and a promotion gate that blocks a challenger regressing beyond tolerance on PR-AUC / ROC-AUC / precision / recall / F1 — or whose metrics were earned on a different dataset. Champion/challenger shadow scoring logs the challenger's would-be decisions on live traffic without ever acting on them. The harness reproduces the published ULB benchmark (PR-AUC 0.704) from the saved artifact as its yardstick.
- **Analyst feedback loop** (`app/governance/feedback.py`, `GET /api/v1/cases/feedback/report`) — analyst decisions are ground truth the system already owns: blocked cases are confirmed fraud, approved cases confirmed legit, each carrying the score it was opened with. The loop sweeps candidate thresholds over those outcomes (precision / recall / F1 in counts at every grid point) and recommends the best-F1 threshold with the tradeoff stated against the current one — extra fraud caught vs. extra false alerts. The report is all it produces: `applied` is always false, and no code path in the module writes a threshold anywhere.
- **Point-in-time feature store** (`app/streaming/freshness.py`) — versioned streaming features stamped with event time: an as-of snapshot returns exactly what a scorer could have seen at that instant (no future leakage into reconstructions). A freshness monitor flags features older than their per-feature age limit, and the store scorer enforces the verdict: in degrade mode stale features are dropped (rules fail closed) with an explicit `degraded` flag naming them; in refuse mode scoring raises `StaleFeatureError` rather than resting a decision on expired data. Time-dependent behaviour is tested against a synthetic clock, to the second.
- **Case management** (`app/cases/`, `app/api/cases.py`) — the analyst review queue: cases opened from flagged predictions with the evidence snapshotted, priority ordering, assignment, approve / block / escalate decisions, and an append-only audit log per case. The rule-tuning sandbox replays labelled history against declarative rule sets and reports precision/recall deltas (new catches vs. new false alerts) *before* any rule change is activated. A candidate set can also run in **shadow mode** (`app/cases/shadow_rules.py`, `POST /api/v1/cases/shadow/evaluate`): it scores the same snapshots as the active set, its would-be alerts are logged, and the active set's decision is the only one returned — the comparison report (agreement rate, would-block / would-miss deltas, per-rule fire deltas) is what a promotion review reads.

The demo's **Stream monitor** tab runs a JavaScript port of the streaming velocity engine — same windows, features and weights as the Python processor, kept honest by an automated Python↔JS parity test. The stream there is simulated locally; the scoring logic is the real thing.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    A[💳 Transaction] --> B[Data Pipeline<br/>ingestion + features]
    B --> C[FastAPI ML API<br/>real-time inference]
    C --> D{ Fraud<br/>score }
    D -->|flag| E[🚨 Alert + audit log]
    D -->|clear| F[✅ Approved]
    C --> G[(PostgreSQL<br/>transactions · predictions · audit)]
    G --> H[📊 React Dashboard<br/>analytics + SHAP explanations]
    I[Training Pipeline<br/>feature engineering + SHAP] -.-> C
```

- **ML API** — FastAPI service for fraud scoring with per-decision feature contributions (SHAP when a trained tree model and SHAP are available)
- **Analytics Dashboard** — React/TypeScript interface for monitoring and analytics
- **ML Pipeline** — XGBoost benchmark on public ULB data (`train_public_dataset.py`) plus a synthetic-data trainer for the API schema (`train_model.py`); see "What is real and what is simulated" above
- **Data Pipeline** — Transaction ingestion and feature computation at scoring time
- **Database** — PostgreSQL for transactions, predictions, and audit logs

Deeper dives: [ARCHITECTURE.md](ARCHITECTURE.md) · [DEPLOYMENT.md](DEPLOYMENT.md) · [QUICKSTART.md](QUICKSTART.md)

---

## 🚀 Quick Start

```bash
git clone https://github.com/amlakbekaluachule/SafePay.git
cd SafePay

# Start all services
docker compose up --build

# In another terminal, train the API-schema model.
# NOTE: this uses synthetic data (see "What is real and what is simulated").
# For the real-data ULB benchmark, run training/train_public_dataset.py.
docker compose exec backend python training/train_model.py
docker compose restart backend
```

Then open:

- **Dashboard** — http://localhost:3000
- **API docs** — http://localhost:8000/docs
- **API** — http://localhost:8000/api/v1

Full local-development setup is in [QUICKSTART.md](QUICKSTART.md).

---

## 📁 Project Structure

```
SafePay/
├── backend/              # ML API and training pipeline
│   ├── app/
│   │   ├── api/         # API endpoints
│   │   ├── models/      # Database models
│   │   ├── ml/          # ML models and inference
│   │   ├── services/    # Business logic
│   │   └── main.py      # FastAPI app
│   ├── training/        # Model training scripts
│   ├── alembic/         # Database migrations
│   └── requirements.txt
├── frontend/            # React dashboard
│   ├── src/
│   │   ├── components/  # React components
│   │   ├── services/    # API clients
│   │   └── App.tsx
│   └── package.json
├── docker-compose.yml
├── ARCHITECTURE.md
├── DEPLOYMENT.md
└── QUICKSTART.md
```

---

<div align="center">

Built by [**Amlakbekalu Achule**](https://github.com/amlakbekaluachule) · Columbia University

<sub>If SafePay helps you or sparks an idea, a ⭐ helps other builders find it.</sub>

</div>
