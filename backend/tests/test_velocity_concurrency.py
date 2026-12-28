"""Regression tests for tracker thread-safety and redelivery dedup.

Two production hazards motivated these:

- The tracker is shared between the asyncio stream worker and FastAPI's
  threadpool endpoints. Its buffer insert touches two parallel lists;
  unsynchronised concurrent inserts can misalign them.
- The Redis Streams transport is at-least-once: an entry scored by a
  consumer that dies before acking is delivered again. Without dedup the
  redelivery is counted twice in every velocity window.
"""
import threading

from app.streaming.events import TransactionEvent
from app.streaming.velocity import VelocityTracker

BASE = 1_700_000_000.0


def ev(card="card-1", amount=50.0, t=0.0, **kw):
    return TransactionEvent(
        card_id=card,
        user_id=kw.pop("user_id", "user-1"),
        amount=amount,
        merchant_id=kw.pop("merchant_id", "m-1"),
        merchant_category=kw.pop("merchant_category", "retail"),
        timestamp=BASE + t,
        **kw,
    )


def test_redelivered_event_is_not_counted_twice():
    tracker = VelocityTracker()
    original = ev(t=0, device_id="phone")
    first = tracker.observe(original)
    # A redelivery reconstructs the event from the wire: a different
    # object carrying the same event_id.
    clone = TransactionEvent.from_dict(original.to_dict())
    assert clone is not original and clone.event_id == original.event_id
    second = tracker.observe(clone)
    assert second.txn_count_24h == first.txn_count_24h == 1
    assert second.amount_sum_24h == 50.0
    # A genuinely new event still counts.
    third = tracker.observe(ev(t=30, device_id="phone"))
    assert third.txn_count_24h == 2


def test_dedup_does_not_merge_distinct_events_with_same_fields():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0))
    f = tracker.observe(ev(t=0))  # same fields, fresh event_id
    assert f.txn_count_24h == 2


def test_concurrent_observe_keeps_state_consistent():
    tracker = VelocityTracker()
    n_threads, per_thread = 8, 250
    barrier = threading.Barrier(n_threads)
    errors = []

    def worker(w):
        try:
            barrier.wait(timeout=10)
            for i in range(per_thread):
                # Distinct, non-overlapping timestamps per worker so the
                # final state is fully determined.
                tracker.observe(ev(amount=10.0, t=w * per_thread + i))
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)

    assert not errors
    total = n_threads * per_thread
    final = tracker.observe(ev(amount=10.0, t=total + 1))
    assert final.txn_count_24h == total + 1
    assert final.amount_sum_24h == 10.0 * (total + 1)
    # Internal invariant: the parallel buffers never misaligned.
    state = tracker._cards["card-1"]
    assert len(state.timestamps) == len(state.events) == total + 1
    assert state.timestamps == sorted(state.timestamps)
    assert all(
        ts == e.timestamp for ts, e in zip(state.timestamps, state.events)
    )
    assert len(state.event_ids) == total + 1


def test_concurrent_observe_and_reset_do_not_raise():
    tracker = VelocityTracker()
    stop = threading.Event()
    errors = []

    def writer():
        i = 0
        try:
            while not stop.is_set():
                tracker.observe(ev(card="shared", t=float(i % 5000)))
                i += 1
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=writer) for _ in range(4)]
    for th in threads:
        th.start()
    for _ in range(50):
        tracker.reset("shared")
        tracker.card_count()
    stop.set()
    for th in threads:
        th.join(timeout=30)
    assert not errors
