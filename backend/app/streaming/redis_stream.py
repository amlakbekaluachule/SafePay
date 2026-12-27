"""Optional Redis Streams transport for the streaming scoring path.

The in-process queue is the right default for a single replica and for the
demo. A multi-replica deployment needs a real broker so velocity state is
built from *one* ordered stream per card population, not per process.
Redis Streams provides that with consumer groups: each entry is delivered
to exactly one consumer, acknowledged after scoring, and redelivered if a
consumer dies mid-flight -- the delivery semantics a fraud pipeline needs.

This module is deliberately thin and transport-only:

- :class:`RedisStreamProducer` serialises events with ``XADD``.
- :class:`RedisStreamConsumer` reads via a consumer group and feeds a
  :class:`~app.streaming.processor.StreamProcessor`, acking only after a
  decision exists (a scoring crash leaves the entry pending for
  redelivery instead of losing a transaction silently).

``redis`` is an optional dependency. When it (or ``REDIS_URL``) is absent,
:func:`redis_available` returns False and the application stays on the
in-process path; nothing else in the codebase imports this module
unconditionally.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app.streaming.events import TransactionEvent
from app.streaming.processor import StreamProcessor

logger = logging.getLogger(__name__)

DEFAULT_STREAM_KEY = "safepay:transactions"
DEFAULT_GROUP = "safepay-scorers"


def redis_available() -> bool:
    """True when the redis client library is importable."""
    try:
        import redis  # noqa: F401
    except ImportError:
        return False
    return True


def create_client(redis_url: str):
    """Create a redis-py client (raises ImportError if redis is absent)."""
    import redis

    return redis.Redis.from_url(redis_url, decode_responses=True)


class RedisStreamProducer:
    """Publishes transaction events to a Redis Stream."""

    def __init__(self, client: Any, stream_key: str = DEFAULT_STREAM_KEY) -> None:
        self._client = client
        self.stream_key = stream_key

    def publish(self, event: TransactionEvent) -> str:
        """Append ``event`` to the stream; returns the entry id."""
        fields = {k: ("" if v is None else str(v)) for k, v in event.to_dict().items()}
        return self._client.xadd(self.stream_key, fields)

    def publish_many(self, events: List[TransactionEvent]) -> List[str]:
        return [self.publish(e) for e in events]


class RedisStreamConsumer:
    """Consumer-group reader that scores entries with a StreamProcessor.

    The consumer is synchronous and step-based (:meth:`poll_once`) rather
    than an infinite loop, which keeps it embeddable in any supervisor --
    an asyncio task, a Celery beat job, or a test.
    """

    def __init__(
        self,
        client: Any,
        processor: StreamProcessor,
        stream_key: str = DEFAULT_STREAM_KEY,
        group: str = DEFAULT_GROUP,
        consumer: str = "scorer-1",
        block_ms: int = 1000,
    ) -> None:
        self._client = client
        self.processor = processor
        self.stream_key = stream_key
        self.group = group
        self.consumer = consumer
        self.block_ms = block_ms
        self._group_ready = False

    def ensure_group(self) -> None:
        """Create the consumer group (idempotent; starts at the tail)."""
        if self._group_ready:
            return
        try:
            self._client.xgroup_create(self.stream_key, self.group, id="$", mkstream=True)
        except Exception as exc:  # BUSYGROUP means another replica won the race
            if "BUSYGROUP" not in str(exc):
                raise
        self._group_ready = True

    def poll_once(self, count: int = 100) -> int:
        """Read and score up to ``count`` new entries.

        Returns the number of entries scored. Each entry is acked only
        after :meth:`StreamProcessor.process_one` returns a decision; on a
        scoring exception the entry stays pending for redelivery and the
        error is counted on the processor stats.
        """
        self.ensure_group()
        response = self._client.xreadgroup(
            self.group,
            self.consumer,
            {self.stream_key: ">"},
            count=count,
            block=self.block_ms,
        )
        scored = 0
        if not response:
            return 0
        for _stream, entries in response:
            for entry_id, fields in entries:
                try:
                    event = TransactionEvent.from_dict(self._decode(fields))
                    self.processor.process_one(event)
                except Exception:
                    logger.exception("failed to score stream entry %s", entry_id)
                    continue  # leave pending for redelivery
                self._client.xack(self.stream_key, self.group, entry_id)
                scored += 1
        return scored

    @staticmethod
    def _decode(fields: Dict[Any, Any]) -> Dict[str, Any]:
        """Normalise redis-py field dicts (bytes or str) to event payloads."""
        out: Dict[str, Any] = {}
        for key, value in fields.items():
            k = key.decode() if isinstance(key, bytes) else str(key)
            v = value.decode() if isinstance(value, bytes) else value
            if k in ("amount", "timestamp"):
                v = float(v)
            elif v == "":
                v = None
            out[k] = v
        return out
