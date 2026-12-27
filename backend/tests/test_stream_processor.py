"""Tests for the stream processor on synthetic event streams."""
import asyncio

import pytest

from app.streaming.events import TransactionEvent
from app.streaming.processor import StreamProcessor

BASE = 1_700_000_000.0


def ev(card="card-1", amount=50.0, t=0.0, **kw):
    return TransactionEvent(
        card_id=card,
        user_id=kw.pop("user_id", "user-1"),
        amount=amount,
        merchant_id=kw.pop("merchant_id", "m-1"),
        merchant_category="retail",
        timestamp=BASE + t,
        **kw,
    )


def normal_stream(n=20, card="card-1"):
    """One modest purchase every ten minutes: should never alert."""
    return [
        ev(card=card, amount=25.0 + (i % 5), t=i * 600.0, device_id="phone",
           ip_address="1.1.1.1")
        for i in range(n)
    ]


def card_testing_stream(card="card-9"):
    """25 one-dollar probes inside a minute: the breach-probing pattern."""
    return [ev(card=card, amount=1.0, t=i * 2.0) for i in range(25)]


def test_normal_stream_produces_no_alerts():
    proc = StreamProcessor()
    decisions = proc.process_many(normal_stream())
    assert len(decisions) == 20
    assert not any(d.is_alert for d in decisions)
    assert proc.stats.processed == 20
    assert proc.stats.alerts == 0


def test_card_testing_stream_alerts():
    proc = StreamProcessor()
    decisions = proc.process_many(card_testing_stream())
    alerts = [d for d in decisions if d.is_alert]
    assert alerts, "burst of tiny probes must alert"
    assert alerts[-1].features["txn_count_1m"] >= 20
    assert proc.stats.alerts == len(alerts)
    assert len(proc.recent_alerts()) == len(alerts)


def test_decision_carries_features_and_contributions():
    proc = StreamProcessor()
    decisions = proc.process_many(card_testing_stream())
    last = decisions[-1]
    assert last.probability >= proc.alert_threshold
    assert "burst_1m" in last.contributions
    assert last.latency_ms >= 0


def test_custom_scorer_is_used():
    proc = StreamProcessor(scorer=lambda e, f: 0.99)
    d = proc.process_one(ev())
    assert d.probability == 0.99 and d.is_alert


def test_scorer_output_is_clamped():
    proc = StreamProcessor(scorer=lambda e, f: 7.5)
    d = proc.process_one(ev())
    assert d.probability == 1.0


def test_scorer_failure_counts_error_and_raises():
    def boom(e, f):
        raise RuntimeError("scorer down")

    proc = StreamProcessor(scorer=boom)
    with pytest.raises(RuntimeError):
        proc.process_one(ev())
    assert proc.stats.errors == 1
    assert proc.stats.processed == 0


def test_stats_mean_latency_and_alert_rate():
    proc = StreamProcessor()
    proc.process_many(card_testing_stream())
    s = proc.stats.to_dict()
    assert s["processed"] == 25
    assert s["mean_latency_ms"] >= 0
    assert 0 < s["alert_rate"] <= 1


@pytest.mark.asyncio
async def test_async_worker_processes_queue():
    proc = StreamProcessor()
    await proc.start()
    for e in normal_stream(5):
        await proc.submit(e)
    await proc.stop()
    assert proc.stats.processed == 5


@pytest.mark.asyncio
async def test_async_worker_survives_bad_event():
    def flaky(e, f):
        if e.amount == 13.0:
            raise RuntimeError("bad event")
        return 0.1

    proc = StreamProcessor(scorer=flaky)
    await proc.start()
    await proc.submit(ev(amount=10.0, t=0))
    await proc.submit(ev(amount=13.0, t=1))
    await proc.submit(ev(amount=10.0, t=2))
    await proc.stop()
    assert proc.stats.processed == 2
    assert proc.stats.errors == 1


def test_submit_nowait_counts_drops_when_full():
    proc = StreamProcessor(queue_size=2)
    results = [proc.submit_nowait(ev(t=float(i))) for i in range(4)]
    assert results == [True, True, False, False]
    assert proc.stats.dropped == 2
    assert proc.queue_depth() == 2
