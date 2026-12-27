"""Streaming scoring: real-time transaction events with velocity features.

The batch prediction path scores one transaction against 30 days of stored
history. That is fine for an API demo but it is not how production fraud
systems work: they consume an event stream and maintain *streaming state*
(per-card sliding windows) so that burst behaviour -- card testing, account
takeover, bust-out -- is visible at scoring time with millisecond latency.

This package implements that path:

- :mod:`app.streaming.events` -- the event schema.
- :mod:`app.streaming.velocity` -- per-card sliding-window feature store.
- :mod:`app.streaming.processor` -- queue-based stream processor that joins
  velocity features to a scorer and emits alert decisions.
- :mod:`app.streaming.redis_stream` -- optional Redis Streams transport so
  the same processor can run against a real broker instead of the
  in-process queue (falls back cleanly when Redis is not configured).

Everything is deterministic with respect to event timestamps: features are
computed from event time, never wall-clock time, so replays and tests are
reproducible.
"""
from app.streaming.events import TransactionEvent
from app.streaming.velocity import VelocityTracker, VelocityFeatures
from app.streaming.processor import StreamProcessor, StreamDecision

__all__ = [
    "TransactionEvent",
    "VelocityTracker",
    "VelocityFeatures",
    "StreamProcessor",
    "StreamDecision",
]
