"""Tests for the Redis Streams transport, using an in-memory fake client.

The fake implements just the redis-py surface the transport uses
(XADD / XGROUP CREATE / XREADGROUP / XACK) with real consumer-group
semantics -- delivered-but-unacked entries are not redelivered to a plain
'>' read -- so the ack/redelivery behaviour is genuinely exercised
without needing a Redis server in CI.
"""
import pytest

from app.streaming.events import TransactionEvent
from app.streaming.processor import StreamProcessor
from app.streaming.redis_stream import RedisStreamConsumer, RedisStreamProducer

BASE = 1_700_000_000.0


class FakeRedis:
    def __init__(self):
        self.streams = {}   # key -> list[(entry_id, fields)]
        self.pending = {}   # (stream, group) -> {entry_id: consumer}
        self.acked = []
        self._seq = 0

    def xadd(self, key, fields):
        self._seq += 1
        entry_id = f"{self._seq}-0"
        self.streams.setdefault(key, []).append((entry_id, dict(fields)))
        return entry_id

    def xgroup_create(self, key, group, id="$", mkstream=False):
        self.streams.setdefault(key, [])
        self.pending.setdefault((key, group), {})
        return True

    def xreadgroup(self, group, consumer, streams, count=100, block=0):
        out = []
        for key, _ in streams.items():
            delivered = self.pending.setdefault((key, group), {})
            fresh = [
                (eid, f) for eid, f in self.streams.get(key, [])
                if eid not in delivered and eid not in self.acked
            ][:count]
            for eid, _f in fresh:
                delivered[eid] = consumer
            if fresh:
                out.append((key, fresh))
        return out

    def xack(self, key, group, entry_id):
        self.acked.append(entry_id)
        self.pending.get((key, group), {}).pop(entry_id, None)
        return 1


def make_event(i, amount=25.0):
    return TransactionEvent(
        card_id="card-1", user_id="user-1", amount=amount, merchant_id="m-1",
        merchant_category="retail", timestamp=BASE + i * 600.0,
        device_id="phone", ip_address="1.1.1.1",
    )


def test_producer_consumer_round_trip_scores_and_acks():
    client = FakeRedis()
    producer = RedisStreamProducer(client)
    processor = StreamProcessor()
    consumer = RedisStreamConsumer(client, processor)

    ids = producer.publish_many([make_event(i) for i in range(5)])
    assert len(ids) == 5
    scored = consumer.poll_once()
    assert scored == 5
    assert processor.stats.processed == 5
    assert client.acked == ids
    # Second poll: nothing new, nothing double-scored.
    assert consumer.poll_once() == 0
    assert processor.stats.processed == 5


def test_failed_entry_is_not_acked_and_stays_pending():
    client = FakeRedis()
    producer = RedisStreamProducer(client)

    calls = {"n": 0}

    def flaky(event, features):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient scorer failure")
        return 0.1

    processor = StreamProcessor(scorer=flaky)
    consumer = RedisStreamConsumer(client, processor)
    entry_id = producer.publish(make_event(0))

    assert consumer.poll_once() == 0          # scored 0: the only entry failed
    assert entry_id not in client.acked       # left pending for redelivery
    assert processor.stats.errors == 1


def test_group_creation_is_idempotent():
    client = FakeRedis()
    consumer = RedisStreamConsumer(client, StreamProcessor())
    consumer.ensure_group()
    consumer.ensure_group()  # must not raise
    assert consumer.poll_once() == 0


def test_decode_handles_bytes_fields():
    fields = {b"card_id": b"c1", b"amount": b"12.5", b"timestamp": b"1700000000.0",
              b"device_id": b""}
    decoded = RedisStreamConsumer._decode(fields)
    assert decoded["card_id"] == "c1"
    assert decoded["amount"] == 12.5
    assert decoded["device_id"] is None
