"""Stream processor: joins velocity state to a scorer, emits decisions.

Two execution modes share one synchronous core (:meth:`process_one`), so
the behaviour verified in tests is the behaviour that runs live:

- **Synchronous** -- callers push events one at a time (the REST endpoint,
  replays, tests).
- **Asynchronous** -- an :class:`asyncio.Queue` with a worker task, for the
  long-running consumer (in-process or fed from Redis Streams). The queue
  is bounded: when a producer outruns the scorer the queue applies
  backpressure instead of growing memory without limit, and dropped-on-full
  submissions are counted rather than silently lost.

The scorer is pluggable. The default is the transparent velocity rules
layer (:func:`app.streaming.velocity.velocity_risk_score`); a deployment
can inject a model-backed scorer that also consumes velocity features.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional

from app.streaming.device_graph import DeviceVelocityTracker, device_risk_contributions
from app.streaming.events import TransactionEvent
from app.streaming.explain import explain_score
from app.streaming.velocity import VelocityFeatures, VelocityTracker, velocity_risk_score

logger = logging.getLogger(__name__)

#: A scorer maps (event, velocity features) to a probability in [0, 1].
Scorer = Callable[[TransactionEvent, VelocityFeatures], float]


def default_scorer(event: TransactionEvent, features: VelocityFeatures) -> float:
    """Default scorer: the transparent velocity rules layer."""
    score, _ = velocity_risk_score(features)
    return score


@dataclass
class StreamDecision:
    """The outcome of scoring one event on the stream."""

    event_id: str
    card_id: str
    probability: float
    is_alert: bool
    features: Dict[str, float]
    contributions: Dict[str, float] = field(default_factory=dict)
    latency_ms: float = 0.0
    #: Signed score decomposition from the explanation engine. Present
    #: only when the default (rules) scorer produced the probability:
    #: the engine explains the rules layer, and attaching its ledger to
    #: an opaque custom model's score would misattribute the decision.
    explanation: Optional[Dict[str, object]] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "event_id": self.event_id,
            "card_id": self.card_id,
            "probability": self.probability,
            "is_alert": self.is_alert,
            "features": self.features,
            "contributions": self.contributions,
            "latency_ms": round(self.latency_ms, 3),
            "explanation": self.explanation,
        }


@dataclass
class StreamStats:
    processed: int = 0
    alerts: int = 0
    errors: int = 0
    dropped: int = 0
    total_latency_ms: float = 0.0

    @property
    def mean_latency_ms(self) -> float:
        return self.total_latency_ms / self.processed if self.processed else 0.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "processed": self.processed,
            "alerts": self.alerts,
            "errors": self.errors,
            "dropped": self.dropped,
            "mean_latency_ms": round(self.mean_latency_ms, 3),
            "alert_rate": round(self.alerts / self.processed, 4) if self.processed else 0.0,
        }


class StreamProcessor:
    """Scores a stream of transaction events with velocity context.

    Args:
        tracker: velocity state store (a fresh one is created by default).
        scorer: probability function; defaults to the velocity rules layer.
        alert_threshold: probability at or above which an event is an alert.
        queue_size: bound on the async queue (backpressure point).
        alert_buffer: how many recent alerts to retain for inspection.
    """

    def __init__(
        self,
        tracker: Optional[VelocityTracker] = None,
        scorer: Optional[Scorer] = None,
        alert_threshold: float = 0.5,
        queue_size: int = 10_000,
        alert_buffer: int = 500,
    ) -> None:
        self.tracker = tracker or VelocityTracker()
        # Cross-card device-graph layer: catches spray attacks the
        # per-card rules structurally cannot see. Part of the default
        # rules stack only — a custom scorer owns its whole decision.
        self.device_tracker = DeviceVelocityTracker()
        self.scorer = scorer or default_scorer
        self._uses_default_scorer = scorer is None
        self.alert_threshold = alert_threshold
        self.stats = StreamStats()
        self._queue: "asyncio.Queue[TransactionEvent]" = asyncio.Queue(maxsize=queue_size)
        self._worker: Optional[asyncio.Task] = None
        self._alerts: Deque[StreamDecision] = deque(maxlen=alert_buffer)
        self._decisions: Deque[StreamDecision] = deque(maxlen=alert_buffer)

    # -- synchronous core ---------------------------------------------------
    def process_one(self, event: TransactionEvent) -> StreamDecision:
        """Score one event now. This is the single code path used by both
        the sync API and the async worker."""
        started = time.perf_counter()
        try:
            features = self.tracker.observe(event)
            probability = float(self.scorer(event, features))
            probability = min(max(probability, 0.0), 1.0)
            _, contributions = velocity_risk_score(features)
            explanation = None
            if self._uses_default_scorer:
                device_contrib = device_risk_contributions(
                    self.device_tracker.observe(event)
                )
                if device_contrib:
                    # The device layer firing voids the card-level
                    # protective contributions for this decision: their
                    # premise is "the context looks normal", and a
                    # device spraying cards is not a normal context.
                    # (Without this, a spray card's own 'known device /
                    # typical amount' reassurance nearly cancels the
                    # device-layer alarm — see the adversarial suite.)
                    contributions = {
                        k: v for k, v in contributions.items() if v >= 0
                    }
                    contributions = {**contributions, **device_contrib}
                    raw = max(0.0, sum(contributions.values()))
                    probability = raw / (1.0 + raw) if raw > 0 else 0.0
                explanation = explain_score(
                    features,
                    extra_contributions=device_contrib or None,
                    protective_suspended=bool(device_contrib),
                ).to_dict()
        except Exception:
            self.stats.errors += 1
            raise
        latency_ms = (time.perf_counter() - started) * 1000.0
        decision = StreamDecision(
            event_id=event.event_id,
            card_id=event.card_id,
            probability=round(probability, 4),
            is_alert=probability >= self.alert_threshold,
            features=features.to_dict(),
            contributions=contributions,
            latency_ms=latency_ms,
            explanation=explanation,
        )
        self.stats.processed += 1
        self.stats.total_latency_ms += latency_ms
        self._decisions.append(decision)
        if decision.is_alert:
            self.stats.alerts += 1
            self._alerts.append(decision)
        return decision

    def process_many(self, events: List[TransactionEvent]) -> List[StreamDecision]:
        """Score a batch synchronously (replays, sandbox runs, tests)."""
        return [self.process_one(e) for e in events]

    # -- asynchronous worker --------------------------------------------------
    async def start(self) -> None:
        """Start the background worker draining the queue."""
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="safepay-stream-worker")

    async def stop(self) -> None:
        """Stop the worker after the queue drains."""
        if self._worker is not None:
            await self._queue.join()
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    async def submit(self, event: TransactionEvent) -> None:
        """Enqueue an event, waiting for space if the queue is full."""
        await self._queue.put(event)

    def submit_nowait(self, event: TransactionEvent) -> bool:
        """Enqueue without waiting; returns False (and counts a drop) when
        the queue is full, so overload is visible rather than silent."""
        try:
            self._queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            self.stats.dropped += 1
            return False

    async def _run(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                self.process_one(event)
            except Exception:  # a bad event must not kill the stream
                logger.exception("stream event %s failed scoring", event.event_id)
            finally:
                self._queue.task_done()

    # -- inspection -----------------------------------------------------------
    def recent_alerts(self, limit: int = 50) -> List[StreamDecision]:
        return list(self._alerts)[-limit:]

    def recent_decisions(self, limit: int = 50) -> List[StreamDecision]:
        return list(self._decisions)[-limit:]

    def queue_depth(self) -> int:
        return self._queue.qsize()
