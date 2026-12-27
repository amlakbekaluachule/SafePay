# SafePay Architecture

## System Overview

SafePay is a real-time credit card fraud detection platform built with production-grade practices. The system consists of three main components:

1. **ML API (Backend)**: FastAPI-based service for real-time fraud detection
2. **Analytics Dashboard (Frontend)**: React/TypeScript dashboard for monitoring
3. **Database**: PostgreSQL for persistent storage

## Component Details

### ML API (Backend)

**Technology Stack:**
- FastAPI for high-performance async API
- Deterministic rule scorer for demo/API-schema scoring; XGBoost trained offline as a benchmark on public ULB data (see README "Model results")
- SHAP-style feature contributions for explainability where a trained model is loaded
- SQLAlchemy for database ORM
- Alembic for database migrations

**Key Components:**

1. **Fraud Detector** (`app/ml/fraud_detector.py`)
   - Scores with the deterministic rule scorer by default
   - Can load a trained model when one matching the API schema is provided
   - The ULB XGBoost benchmark uses PCA features (V1-V28) and is not a drop-in serving model for the API schema

2. **Feature Engineering** (`app/ml/feature_engineering.py`)
   - Extracts 19 features from transaction data
   - Includes temporal, behavioral, and contextual features
   - Supports user history for advanced features

3. **API Endpoints** (`app/api/`)
   - `/predictions/` - Real-time fraud prediction
   - `/transactions/` - Transaction management
   - `/analytics/` - Analytics and metrics
   - `/health/` - Health checks

4. **Services Layer** (`app/services/`)
   - TransactionService - Transaction operations
   - PredictionService - Prediction management
   - AuditService - Audit logging

5. **Database Models** (`app/models/`)
   - Transaction - Transaction records
   - Prediction - Fraud predictions with explainability
   - AuditLog - System audit trail

### Analytics Dashboard (Frontend)

**Technology Stack:**
- React 18 with TypeScript
- Chart.js for visualizations
- Axios for API communication
- React Router for navigation

**Key Features:**

1. **Dashboard** (`components/Dashboard.tsx`)
   - Real-time statistics
   - Model performance metrics
   - Recent transactions overview

2. **Transactions** (`components/Transactions.tsx`)
   - Transaction listing with filters
   - Detailed transaction view
   - Fraud prediction details with explainability

3. **Analytics** (`components/Analytics.tsx`)
   - Fraud trends over time
   - Transaction volume charts
   - Model metrics visualization

### Database Schema

**Tables:**

1. **transactions**
   - Stores all transaction data
   - Indexed on user_id, card_id, timestamp
   - Includes raw features for audit

2. **predictions**
   - Stores fraud predictions
   - Includes SHAP values and feature contributions
   - Links to transactions via foreign key
   - Supports ground truth labels

3. **audit_logs**
   - Complete audit trail
   - Tracks all system actions
   - Includes IP addresses and user agents

## Data Flow

### Prediction Flow

1. Transaction arrives at `/api/v1/predictions/`
2. TransactionService creates transaction record
3. FeatureEngineer extracts features (with user history if available)
4. FraudDetector performs inference
5. SHAP values computed for explainability
6. Prediction stored in database
7. Audit log created
8. Response returned to client

### Feature Engineering

Features extracted:
- **Basic**: amount, amount_log
- **Temporal**: hour, day_of_week, is_weekend, is_night
- **Categorical**: merchant_category, transaction_type, location_country
- **Behavioral**: transactions_24h, transactions_7d, avg_amount_7d
- **Anomaly**: location_change, unusual_merchant, amount_ratio
- **Device**: has_device_id, has_ip_address

## Model Training

Two separate training paths:
- `backend/training/train_public_dataset.py` — XGBoost benchmark on the real public ULB credit-card dataset (OpenML 1597, 284,807 transactions, 0.172% fraud). Held-out results in `backend/training/results/ulb_creditcard_metrics.md`. Offline benchmark only; PCA features do not match the API schema.
- `backend/training/train_model.py` — synthetic-data trainer (20,000 samples, 5% fraud) that keeps the API schema runnable end to end. Its metrics say nothing about real-world fraud performance.

## Explainability

SafePay provides model explainability through:
1. **SHAP Values**: Feature-level contribution scores
2. **Feature Contributions**: Human-readable explanations
3. **Top Features**: Highlighted in dashboard

This enables:
- Regulatory compliance
- Model debugging
- Business understanding
- Trust and transparency

## Scalability Considerations

### API Scaling
- Stateless design enables horizontal scaling
- Use load balancer (nginx, HAProxy)
- Consider Redis for caching user history

### Database Scaling
- Read replicas for analytics queries
- Partitioning by timestamp for large datasets
- Connection pooling (already configured)

### Model Serving
- Current: In-process model loading
- Future: Consider dedicated model serving (TensorFlow Serving, TorchServe, or custom)

## Security

### Current Implementation
- Input validation via Pydantic
- SQL injection protection via SQLAlchemy
- CORS configuration
- Audit logging

### Production Recommendations
- Add authentication (JWT tokens)
- Rate limiting
- HTTPS/TLS
- API key management
- Database encryption at rest
- Secure model storage

## Advanced Subsystems

### Streaming scoring (`backend/app/streaming/`)

The batch prediction path scores against stored history; the streaming
path maintains live per-card state instead. `VelocityTracker` keeps each
card's last 24h of events in timestamp order and derives half-open
sliding windows (1m / 10m / 1h / 24h) from that single buffer, so every
window is consistent by construction and features depend only on event
time (replays are deterministic). `StreamProcessor` joins those features
to a pluggable scorer — by default a transparent rules layer whose
per-signal contributions are returned with every decision — and runs
either synchronously, on a bounded `asyncio` queue (backpressure with
counted drops), or behind Redis Streams consumer groups where entries
are acked only after a decision exists. Endpoints: `/api/v1/stream/*`.

### Drift monitoring (`backend/app/monitoring/`)

`DriftMonitor` compares a reference window with current traffic per
feature using PSI (reference-decile bins) and a two-sample KS test with
asymptotic p-values. Grading requires both effect size and significance
on the KS leg so large samples cannot alert on trivial shifts. Missing
features raise rather than skip. Endpoints: `/api/v1/monitoring/*`.

### Model governance (`backend/app/governance/`)

`ModelRegistry` is a file-backed, atomically-written registry with a
candidate → challenger → champion lifecycle and the invariant of exactly
one champion. `EvaluationHarness.decide_promotion` compares a
challenger's stored metrics against the champion's under absolute
regression tolerances per guarded metric and refuses cross-dataset
comparisons; `promote_if_allowed` records rejections in the registry
instead of failing silently. `ShadowScorer` runs a challenger alongside
the champion on live traffic, logging would-be decisions and the
disagreement matrix without acting on them. `benchmark.py` regenerates
the published ULB stratified split (seed 42) and re-scores the saved
artifact so the yardstick itself is continuously verified.

### Case management (`backend/app/cases/`, `app/services/case_service.py`)

Flagged predictions become `ReviewCase` rows with the score and model
version snapshotted at creation. `CaseService` owns the queue
(priority-ordered), assignment, and approve / block / escalate
decisions; every mutation appends an immutable `CaseAction` row in the
same transaction. The rule-tuning sandbox (`app/cases/sandbox.py`)
replays labelled feature snapshots through declarative rule sets
(`app/cases/rules.py`, whose default set mirrors the live velocity
scorer) and reports precision/recall deltas before activation.
Endpoints: `/api/v1/cases/*`.

## Monitoring & Observability

### Logging
- Structured logging with Python logging
- Log levels configurable
- Audit trail in database

### Metrics (Future)
- Prometheus metrics endpoint
- Custom metrics for:
  - Prediction latency
  - Fraud rate
  - Model performance
  - API throughput

### Alerting (Future)
- Fraud rate thresholds
- Model performance degradation
- System health alerts

## Deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) for detailed deployment instructions.

### Docker Compose
- Single command deployment
- Development and production configurations
- Service dependencies managed

### Production
- Separate containers for each service
- Use orchestration (Kubernetes, ECS)
- CI/CD pipeline integration
- Blue-green deployments for zero downtime

## Future Enhancements

1. **Real-time Streaming**
   - Kafka/Kinesis integration
   - Stream processing pipeline

2. **Advanced ML**
   - Online learning
   - Model versioning
   - A/B testing framework

3. **Feature Store**
   - Dedicated feature store (Feast, Tecton)
   - Real-time feature serving

4. **Enhanced Dashboard**
   - Real-time WebSocket updates
   - Custom alerting rules
   - Advanced visualizations

5. **Model Monitoring**
   - Data drift detection
   - Model performance tracking
   - Automated retraining

