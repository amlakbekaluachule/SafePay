"""End-to-end tests for the streaming API via FastAPI's TestClient."""
import pytest
from fastapi.testclient import TestClient

from app.api.stream import reset_stream_processor
from app.main import app

BASE = 1_700_000_000.0


@pytest.fixture()
def client():
    reset_stream_processor()
    with TestClient(app) as c:
        yield c
    reset_stream_processor()


def payload(i, amount=25.0, card="card-1"):
    return {
        "card_id": card,
        "user_id": "user-1",
        "amount": amount,
        "merchant_id": "m-1",
        "merchant_category": "retail",
        "timestamp": BASE + i * 600.0,
        "device_id": "phone",
        "ip_address": "1.1.1.1",
    }


def test_score_single_event(client):
    r = client.post("/api/v1/stream/events", json=payload(0))
    assert r.status_code == 200
    body = r.json()
    assert body["card_id"] == "card-1"
    assert body["is_alert"] is False
    assert body["features"]["txn_count_24h"] == 1.0


def test_velocity_state_is_shared_across_requests(client):
    client.post("/api/v1/stream/events", json=payload(0))
    r = client.post("/api/v1/stream/events", json=payload(1))
    assert r.json()["features"]["txn_count_24h"] == 2.0


def test_batch_burst_produces_alerts_and_stats(client):
    batch = [payload(i, amount=1.0, card="card-9") for i in range(25)]
    for p in batch:  # compress into one minute: card-testing pattern
        p["timestamp"] = BASE + (batch.index(p) * 2.0)
    r = client.post("/api/v1/stream/events/batch", json=batch)
    assert r.status_code == 200
    decisions = r.json()
    assert any(d["is_alert"] for d in decisions)

    alerts = client.get("/api/v1/stream/alerts").json()
    assert len(alerts) >= 1
    stats = client.get("/api/v1/stream/stats").json()
    assert stats["processed"] == 25
    assert stats["alerts"] == len(alerts)
    assert stats["cards_tracked"] == 1


def test_invalid_event_rejected(client):
    bad = payload(0, amount=-3.0)
    r = client.post("/api/v1/stream/events", json=bad)
    assert r.status_code == 422
