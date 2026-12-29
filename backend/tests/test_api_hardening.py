"""Hardening tests for the classic (non-streaming) API path.

Each test pins a bug found by scrutiny of the REST prediction path,
the feature engineer, the case state machine and the rate limiter:

- ``FeatureEngineer`` windows had no upper bound, so history dated
  *after* the transaction being scored leaked into its features.
- ``POST /predictions`` accepted ``amount = Infinity`` (and empty
  identifiers / free-form currency), unlike the streaming path, which
  rejects non-finite amounts in ``TransactionEvent``.
- A closed (approved/blocked) review case could be re-decided and
  re-assigned, rewriting the analyst record the feedback loop trusts.
- The rate limiter's per-IP bucket dict grew without bound.
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.predictions import get_fraud_detector
from app.database import Base, get_db
from app.main import app
from app.middleware import MAX_TRACKED_CLIENTS, RateLimitMiddleware
from app.ml.feature_engineering import FeatureEngineer
from app.models.prediction import Prediction
from app.models.transaction import Transaction

TS = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


def _history(rows):
    return pd.DataFrame(rows, columns=["amount", "merchant_category", "location_country", "timestamp"])


# -- feature engineering: no future leakage --------------------------------

def test_future_history_does_not_leak_into_features():
    fe = FeatureEngineer()
    history = _history([
        (50.0, "groceries", "US", TS - timedelta(hours=2)),     # genuine past
        (99_999.0, "crypto", "RU", TS + timedelta(hours=2)),    # future-dated
    ])
    txn = {"amount": 100.0, "timestamp": TS,
           "merchant_category": "groceries", "location_country": "US"}
    feats = fe.extract_features(txn, history)
    assert feats["transactions_24h"] == 1
    assert feats["transactions_7d"] == 1
    assert feats["avg_amount_7d"] == pytest.approx(50.0)
    # Ratio against the genuine 7d average, not the future-poisoned one.
    assert feats["amount_ratio_7d_avg"] == pytest.approx(2.0, rel=0.01)
    assert feats["location_change"] == 0.0
    assert feats["unusual_merchant"] == 0.0


def test_future_only_country_does_not_mask_location_change():
    fe = FeatureEngineer()
    history = _history([
        (50.0, "groceries", "US", TS - timedelta(hours=2)),
        (50.0, "groceries", "RU", TS + timedelta(hours=1)),  # future trip
    ])
    txn = {"amount": 60.0, "timestamp": TS,
           "merchant_category": "groceries", "location_country": "RU"}
    feats = fe.extract_features(txn, history)
    # At scoring time the card has never been to RU: it is a change.
    assert feats["location_change"] == 1.0


def test_window_boundaries_still_inclusive():
    fe = FeatureEngineer()
    history = _history([
        (40.0, "groceries", "US", TS),                            # same instant
        (40.0, "groceries", "US", TS - timedelta(hours=24)),      # exactly 24h old
        (40.0, "groceries", "US", TS - timedelta(days=7)),        # exactly 7d old
        (40.0, "groceries", "US", TS - timedelta(days=7, seconds=1)),  # outside 7d
    ])
    txn = {"amount": 40.0, "timestamp": TS,
           "merchant_category": "groceries", "location_country": "US"}
    feats = fe.extract_features(txn, history)
    assert feats["transactions_24h"] == 2
    assert feats["transactions_7d"] == 3


# -- prediction endpoint validation ------------------------------------------

class _StubDetector:
    model_version = "stub-1"
    model_source = "rule_based"

    def predict(self, transaction, user_history=None, threshold=0.5,
                include_explainability=True):
        return {
            "fraud_probability": 0.1, "is_fraud": False, "threshold": threshold,
            "model_version": "stub-1", "inference_time_ms": 0.5,
            "shap_values": {}, "feature_contributions": {},
        }


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_fraud_detector] = lambda: _StubDetector()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


_VALID = {
    "user_id": "user-1", "card_id": "card-1", "amount": 42.50,
    "merchant_id": "m-1", "merchant_category": "groceries",
    "location_country": "US",
}


def test_valid_prediction_still_scores(client):
    r = client.post("/api/v1/predictions/", json=_VALID)
    assert r.status_code == 200
    assert r.json()["fraud_probability"] == 0.1


def test_infinite_amount_is_422(client):
    # Python's json module emits/parses the bare token Infinity; the
    # streaming path rejects non-finite amounts and the REST path must too.
    body = (
        '{"user_id": "u", "card_id": "c", "amount": Infinity,'
        ' "merchant_id": "m", "merchant_category": "groceries",'
        ' "location_country": "US"}'
    )
    r = client.post(
        "/api/v1/predictions/", content=body,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422


@pytest.mark.parametrize("patch", [
    {"amount": -5.0},
    {"amount": 0.0},
    {"user_id": ""},
    {"card_id": ""},
    {"merchant_id": ""},
    {"location_country": ""},
    {"currency": "DOLLARS"},
    {"currency": "US"},
    {"currency": "U1D"},
])
def test_invalid_prediction_requests_are_422(client, patch):
    r = client.post("/api/v1/predictions/", json={**_VALID, **patch})
    assert r.status_code == 422, patch


def test_stream_event_amount_must_be_finite(client):
    body = (
        '{"card_id": "c", "user_id": "u", "amount": Infinity,'
        ' "timestamp": 1768435200.0}'
    )
    r = client.post(
        "/api/v1/stream/events", content=body,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422


# -- case state machine: closed cases are final -------------------------------

def _open_case(client, session_txn_id):
    r = client.post("/api/v1/cases/", json={"transaction_id": session_txn_id})
    assert r.status_code == 200
    return r.json()["id"]


def _seed_transaction(client, suffix="h1", probability=0.93):
    # Reach the session factory through the dependency override.
    override = app.dependency_overrides[get_db]
    gen = override()
    db = next(gen)
    try:
        txn = Transaction(
            id=f"txn-{suffix}", user_id="user-1", card_id="card-1",
            amount=4500.0, currency="USD", merchant_id="m-1",
            merchant_category="electronics", transaction_type="purchase",
            location_country="US",
        )
        pred = Prediction(
            id=f"pred-{suffix}", transaction_id=txn.id,
            fraud_probability=probability, is_fraud=True, threshold=0.5,
            model_version="stub-1", inference_time_ms=1.0,
        )
        db.add(txn)
        db.add(pred)
        db.commit()
        return txn.id
    finally:
        gen.close()


def test_closed_case_cannot_be_redecided_or_reassigned(client):
    txn_id = _seed_transaction(client)
    case_id = _open_case(client, txn_id)

    r = client.post(f"/api/v1/cases/{case_id}/decide",
                    json={"decision": "block", "analyst": "a", "note": "fraud"})
    assert r.status_code == 200 and r.json()["status"] == "blocked"

    # The flip that used to succeed: blocked -> approved.
    r = client.post(f"/api/v1/cases/{case_id}/decide",
                    json={"decision": "approve", "analyst": "b", "note": "flip"})
    assert r.status_code == 422

    r = client.post(f"/api/v1/cases/{case_id}/assign", json={"analyst": "c"})
    assert r.status_code == 422

    # Record is untouched: still blocked, audit has no phantom entries.
    detail = client.get(f"/api/v1/cases/{case_id}").json()
    assert detail["status"] == "blocked"
    assert [a["action"] for a in detail["audit_log"]] == ["created", "block"]


def test_escalated_case_can_still_be_decided(client):
    txn_id = _seed_transaction(client, suffix="h2", probability=0.6)
    case_id = _open_case(client, txn_id)
    r = client.post(f"/api/v1/cases/{case_id}/decide",
                    json={"decision": "escalate", "analyst": "junior"})
    assert r.status_code == 200 and r.json()["status"] == "escalated"
    r = client.post(f"/api/v1/cases/{case_id}/decide",
                    json={"decision": "approve", "analyst": "senior"})
    assert r.status_code == 200 and r.json()["status"] == "approved"


# -- rate limiter: bounded bucket memory ---------------------------------------

def test_rate_limiter_prunes_fully_refilled_buckets():
    mw = RateLimitMiddleware(app=None)
    capacity = 60.0  # settings.RATE_LIMIT_BURST default
    old = 0.0  # long ago in monotonic terms: fully refilled by now
    for i in range(MAX_TRACKED_CLIENTS):
        mw._buckets[f"10.0.0.{i}"] = [capacity, old]
    allowed, _, _ = mw._allow("203.0.113.99")
    assert allowed
    # The stale entries were pruned instead of growing past the cap.
    assert len(mw._buckets) <= MAX_TRACKED_CLIENTS
    assert "203.0.113.99" in mw._buckets


def test_rate_limiter_still_limits_active_client():
    mw = RateLimitMiddleware(app=None)
    key = "198.51.100.7"
    results = [mw._allow(key)[0] for _ in range(200)]
    assert results[0] is True
    assert False in results  # burst exhausts and throttling kicks in
