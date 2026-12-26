"""End-to-end smoke test: no Docker, PostgreSQL, model file, or secrets.

Runs the real FastAPI app against a throwaway SQLite database with the
model path pointing at a nonexistent file, exercising the local fallback
scorer and local explainability. The production path (PostgreSQL via
DATABASE_URL, trained model via training/train_model.py) is unchanged.

Usage (from backend/):
    python scripts/smoke_test.py
Exits non-zero on the first failed check.
"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

_tmp = tempfile.mkdtemp(prefix="safepay-smoke-")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp}/smoke.db")
os.environ.setdefault("MODEL_PATH", f"{_tmp}/no-such-model.pkl")
os.environ.setdefault("FEATURE_METADATA_PATH", f"{_tmp}/no-such-metadata.json")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

CHECKS = []


def check(name, condition, detail=""):
    CHECKS.append((name, bool(condition)))
    print(f"{'PASS' if condition else 'FAIL'}  {name}  {detail}")
    if not condition:
        raise SystemExit(f"smoke test failed: {name} {detail}")


TRANSACTION = {
    "user_id": "smoke_user",
    "card_id": "card_1",
    "amount": 150.50,
    "currency": "USD",
    "merchant_id": "merchant_1",
    "merchant_category": "electronics",
    "transaction_type": "purchase",
    "location_country": "US",
    "location_city": "New York",
    "device_id": "device_1",
    "threshold": 0.5,
    "include_explainability": True,
}


def main():
    with TestClient(app) as client:
        r = client.get("/")
        check("GET /", r.status_code == 200 and r.json()["service"] == "safepay-api")

        r = client.get("/api/v1/health/")
        check("GET /api/v1/health/", r.status_code == 200 and r.json()["status"] == "healthy")

        r = client.get("/api/v1/health/ready")
        body = r.json()
        check("GET /api/v1/health/ready", r.status_code == 200 and body["database_ok"], str(body))

        # First prediction: no user history, fallback scorer.
        r = client.post("/api/v1/predictions/", json=TRANSACTION)
        check("POST /api/v1/predictions/ (first)", r.status_code == 200, r.text[:300])
        pred = r.json()
        check("prediction shape", 0.0 <= pred["fraud_probability"] <= 1.0
              and isinstance(pred["is_fraud"], bool)
              and pred["explainability"]["feature_contributions"])
        txn_id = pred["transaction_id"]

        # Second prediction: exercises the user-history feature path.
        r = client.post("/api/v1/predictions/", json={**TRANSACTION, "amount": 4200.0})
        check("POST /api/v1/predictions/ (with history)", r.status_code == 200, r.text[:300])

        r = client.get(f"/api/v1/predictions/{txn_id}")
        check("GET /api/v1/predictions/{id}",
              r.status_code == 200 and "explainability" in r.json())

        r = client.get("/api/v1/transactions/", params={"limit": 10})
        check("GET /api/v1/transactions/", r.status_code == 200 and len(r.json()) >= 2)

        r = client.get(f"/api/v1/transactions/{txn_id}")
        check("GET /api/v1/transactions/{id}", r.status_code == 200 and r.json()["id"] == txn_id)

        r = client.get("/api/v1/transactions/", params={"is_fraud": True})
        check("GET /api/v1/transactions/?is_fraud=true", r.status_code == 200)

        for path in ("/api/v1/analytics/stats",
                     "/api/v1/analytics/model-metrics",
                     "/api/v1/analytics/fraud-trends"):
            r = client.get(path)
            check(f"GET {path}", r.status_code == 200, r.text[:200])

        stats = client.get("/api/v1/analytics/stats").json()
        check("analytics stats counts predictions", stats["total_transactions"] >= 2, str(stats))

        metrics = client.get("/api/v1/analytics/model-metrics").json()
        check("model metrics shape", metrics["total_predictions"] >= 2
              and "fraud_rate" in metrics and "accuracy" in metrics, str(metrics))

        # CORS preflight from the dashboard origin.
        r = client.options(
            "/api/v1/predictions/",
            headers={"Origin": "http://localhost:3000",
                     "Access-Control-Request-Method": "POST"},
        )
        check("CORS preflight from localhost:3000",
              r.headers.get("access-control-allow-origin") == "http://localhost:3000")

        # CORS for the GitHub Pages live demo origin.
        r = client.options(
            "/api/v1/predictions/",
            headers={"Origin": "https://amlakbekaluachule.github.io",
                     "Access-Control-Request-Method": "POST"},
        )
        check("CORS preflight from GitHub Pages demo",
              r.headers.get("access-control-allow-origin")
              == "https://amlakbekaluachule.github.io")

        # Request-ID propagation + rate-limit headers (scaling middleware).
        r = client.get("/api/v1/transactions/",
                       headers={"X-Request-ID": "smoke-request-1"})
        check("X-Request-ID propagated",
              r.headers.get("x-request-id") == "smoke-request-1")
        check("rate-limit headers present",
              r.headers.get("x-ratelimit-limit") is not None
              and r.headers.get("x-ratelimit-remaining") is not None)

        # Pagination: offset pages through, totals in headers.
        page1 = client.get("/api/v1/transactions/", params={"limit": 1, "offset": 0})
        page2 = client.get("/api/v1/transactions/", params={"limit": 1, "offset": 1})
        check("pagination total header",
              int(page1.headers.get("x-total-count", "0")) >= 2)
        check("pagination pages differ",
              page1.json() and page2.json()
              and page1.json()[0]["id"] != page2.json()[0]["id"])

    print(f"\nAll {len(CHECKS)} smoke checks passed.")


if __name__ == "__main__":
    main()
