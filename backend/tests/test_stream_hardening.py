"""Hardening tests for the streaming API edge.

Covers three scrutiny findings:

- A far-future event timestamp would poison a card's velocity state
  (eviction is relative to the newest event seen), so from_dict rejects
  timestamps beyond a clock-skew allowance.
- The batch endpoint used to score events one by one and 422 midway,
  leaving the earlier events applied — a caller retrying the batch
  double-counted them. Batches are now validated atomically first.
- Batches were unbounded; scoring is synchronous CPU work, so an
  oversized batch is rejected before any work happens.
"""
import time

import pytest
from fastapi.testclient import TestClient

from app.api.stream import MAX_BATCH_EVENTS, reset_stream_processor
from app.main import app
from app.streaming.events import TransactionEvent

BASE = 1_700_000_000.0


@pytest.fixture()
def client():
    reset_stream_processor()
    with TestClient(app) as c:
        yield c
    reset_stream_processor()


def payload(i, amount=25.0, card="card-1", ts=None):
    return {
        "card_id": card,
        "user_id": "user-1",
        "amount": amount,
        "merchant_id": "m-1",
        "merchant_category": "retail",
        "timestamp": BASE + i * 600.0 if ts is None else ts,
        "device_id": "phone",
        "ip_address": "1.1.1.1",
    }


def test_future_dated_event_rejected_and_state_unharmed(client):
    ok = client.post("/api/v1/stream/events", json=payload(0))
    assert ok.status_code == 200

    poison = payload(1, ts=time.time() + 10 * 365 * 24 * 3600)  # ~10 years out
    r = client.post("/api/v1/stream/events", json=poison)
    assert r.status_code == 422

    # The card's real history survived: the next genuine event still
    # sees the first one in its windows.
    nxt = client.post("/api/v1/stream/events", json=payload(2))
    assert nxt.status_code == 200
    assert nxt.json()["features"]["txn_count_24h"] == 2.0


def test_from_dict_rejects_far_future_timestamp():
    with pytest.raises(ValueError):
        TransactionEvent.from_dict(
            {
                "card_id": "c",
                "user_id": "u",
                "amount": 10.0,
                "timestamp": time.time() + 86_400.0,
            }
        )


def test_from_dict_accepts_modest_clock_skew():
    event = TransactionEvent.from_dict(
        {
            "card_id": "c",
            "user_id": "u",
            "amount": 10.0,
            "timestamp": time.time() + 60.0,
        }
    )
    assert event.card_id == "c"


def test_batch_is_atomic_when_one_event_is_bad(client):
    batch = [payload(i) for i in range(5)]
    batch.append(payload(99, ts=time.time() + 10 * 365 * 24 * 3600))
    r = client.post("/api/v1/stream/events/batch", json=batch)
    assert r.status_code == 422
    stats = client.get("/api/v1/stream/stats").json()
    assert stats["processed"] == 0  # nothing was applied before the 422


def test_batch_over_limit_rejected_before_scoring(client):
    batch = [payload(i) for i in range(MAX_BATCH_EVENTS + 1)]
    r = client.post("/api/v1/stream/events/batch", json=batch)
    assert r.status_code == 422
    stats = client.get("/api/v1/stream/stats").json()
    assert stats["processed"] == 0
