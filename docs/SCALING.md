# Scaling SafePay

How the demo, the API, and the data layer fit together — and how each
piece scales from a laptop to a fleet.

## The three surfaces

| Surface | Where it runs | What it does |
|---|---|---|
| **Live demo** (`docs/`) | GitHub Pages (static, CDN) | Seeded transaction simulator + a JS mirror of the backend's feature engineering and rule scorer. Zero backend cost; optionally scores through a real API. |
| **API** (`backend/`) | Render / Fly / Docker anywhere | FastAPI + trained XGBoost model (SHAP explainability), PostgreSQL audit trail. Stateless: any replica can serve any request. |
| **Dashboard** (`frontend/`) | Any static host / Docker | React/TypeScript operations dashboard against the API. |

The demo is deliberately *not* a mock-up: `docs/js/engine.js` reproduces
`FeatureEngineer.extract_features` and `RuleBasedScorer` weight-for-weight
(`node docs/js/engine.test.js` pins the arithmetic), so scores you see on
GitHub Pages are the scores the API's fallback path returns. Connect a
deployed API in the demo's "Connect a real backend" box and the same
stream is scored by the trained model instead, with graceful fallback to
the local engine if the API is unreachable.

## Why the API scales horizontally

- **Stateless request handling.** No server-side sessions; all state is in
  PostgreSQL (transactions, predictions, audit log). Add replicas behind
  any load balancer — `fly scale count N`, Render instance count, or
  `docker compose up --scale backend=N` behind a reverse proxy.
- **Model loaded once per process.** Startup warm-up
  (`WARM_MODEL_ON_STARTUP=true`) loads the model in the lifespan hook;
  inference is read-only afterwards, so workers never contend on it.
  Ship a new model by rolling the deployment (new image / restart),
  which also keeps model versions consistent within a release.
- **Connection pooling is explicit.** `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` /
  `DB_POOL_TIMEOUT` / `DB_POOL_RECYCLE` per process. Budget connections:
  `replicas × workers × (pool + overflow)` must stay under Postgres
  `max_connections`; beyond ~100 connections front Postgres with
  **PgBouncer** (transaction pooling) and shrink per-process pools.
- **Backpressure built in.** Per-IP token-bucket rate limiting
  (`RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_BURST`; health probes exempt),
  `X-RateLimit-*` headers, `429 + Retry-After`. The limiter is per
  process — a safety valve. For a fleet-wide quota enforce at the
  gateway (Cloudflare / ALB / nginx `limit_req`) or with a shared Redis
  counter; the middleware boundary is where that swap happens.
- **Observability.** Every response carries `X-Request-ID` (propagated
  if the client sends one) and `X-Response-Time-Ms`; one structured log
  line per request. `/api/v1/health/` is liveness (no dependencies),
  `/api/v1/health/ready` is readiness (DB ping + model presence) — wire
  the latter to load-balancer / orchestrator health checks
  (`render.yaml` and `fly.toml` already do).
- **Bounded list endpoints.** `GET /api/v1/transactions/` paginates with
  `limit` (≤1000) / `offset` and reports `X-Total-Count`, so dashboards
  never pull unbounded result sets.

## Data layer growth path

1. **Single Postgres** (Render/Fly managed, or Compose locally) — fine to
   thousands of predictions/sec for this workload; writes are small rows.
2. **Indexes**: primary keys plus the user-history lookup
   (`user_id`, `timestamp`) are the hot paths; add a composite index
   there before sharding anything.
3. **Read replicas** for analytics/dashboard queries
   (`/analytics/*` is read-only) once reporting load competes with
   prediction writes.
4. **Partitioning** `transactions`/`predictions`/`audit_logs` by month
   when tables reach tens of millions of rows; archive cold partitions
   to object storage. The audit log is append-only by design.
5. **Feature store**: user-history features are currently computed from
   the transactions table per request (30-day window, capped). At high
   volume, precompute rolling aggregates (24h/7d counts, averages) into
   a Redis/feature-store table updated on write, and read them in O(1).

## Caching

- Model metadata / feature definitions: immutable per release, cache in
  process (already the case).
- Analytics aggregates: cache `/analytics/stats` for 10–30s at the CDN
  or in Redis; they don't need to be exact to the second.
- Never cache prediction responses — each carries an audit record.

## Training & model lifecycle

Training (`backend/training/train_model.py`) is a batch job, kept out of
the request path. At scale: run it on a schedule/queue (cron, GitHub
Actions, or a worker queue like Celery/RQ/SQS), version artifacts
(`model_version` is already recorded per prediction), validate against
the previous model on a holdout, then roll the API deployment. Drift
monitoring hooks naturally onto the audit log: score distribution,
flagged rate, and — once labels arrive — precision/recall by model
version, exactly the metrics the demo's threshold laboratory visualises.

## Deploying the real backend

- **Render**: New → Blueprint → this repo (`render.yaml` provisions the
  API + Postgres, health check wired). Then paste the service URL into
  the live demo's connect box.
- **Fly.io**: `fly launch --no-deploy`, `fly postgres create` +
  `attach`, `fly deploy` (`fly.toml` included).
- **Docker anywhere**: `docker compose up --build` (Postgres + API +
  dashboard, healthchecks included).

Set `CORS_ORIGINS` to your frontend/demo origins in every environment —
the GitHub Pages demo origin is allowed by default so the public demo
can call your deployment.
