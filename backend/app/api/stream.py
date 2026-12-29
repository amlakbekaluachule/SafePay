"""Streaming scoring endpoints.

These expose the stream processor over HTTP so producers that cannot use
the Redis transport (or the in-process queue) can still submit events and
read decisions/stats:

- ``POST /stream/events`` -- score one event with live velocity context.
- ``POST /stream/events/batch`` -- score an ordered batch (replays).
- ``GET  /stream/alerts`` -- recent alert decisions.
- ``GET  /stream/stats`` -- processor counters (processed, alert rate,
  mean latency, drops).

The processor is a process-level singleton: velocity state is inherently
stateful, so all requests in a worker share one tracker. Horizontal
scaling uses the Redis Streams transport with a consumer group instead of
replicating this endpoint's state.
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.streaming.events import TransactionEvent
from app.streaming.graph import RingDetector
from app.streaming.processor import StreamProcessor

router = APIRouter()

#: Upper bound on /events/batch payloads. Scoring is synchronous CPU
#: work per event; an unbounded batch would let one request monopolise
#: the worker. Producers with more history page through in chunks.
MAX_BATCH_EVENTS = 1000

_processor: Optional[StreamProcessor] = None


def get_stream_processor() -> StreamProcessor:
    """Return the process-wide stream processor (created on first use)."""
    global _processor
    if _processor is None:
        _processor = StreamProcessor(alert_threshold=settings.STREAM_ALERT_THRESHOLD)
    return _processor


def reset_stream_processor() -> None:
    """Drop the singleton (tests, controlled restarts)."""
    global _processor
    _processor = None


class StreamEventRequest(BaseModel):
    """One transaction event submitted for streaming scoring."""

    card_id: str = Field(..., min_length=1, description="Card identifier")
    user_id: str = Field(..., min_length=1, description="User identifier")
    amount: float = Field(..., gt=0, allow_inf_nan=False, description="Transaction amount")
    merchant_id: str = Field(default="unknown")
    merchant_category: str = Field(default="unknown")
    timestamp: Optional[float] = Field(
        None, description="Event time, epoch seconds (defaults to now)"
    )
    currency: str = Field(default="USD")
    transaction_type: str = Field(default="purchase")
    location_country: str = Field(default="US")
    location_city: Optional[str] = None
    ip_address: Optional[str] = None
    device_id: Optional[str] = None


class StreamDecisionResponse(BaseModel):
    event_id: str
    card_id: str
    probability: float
    is_alert: bool
    features: dict
    contributions: dict
    latency_ms: float
    explanation: Optional[dict] = None


@router.post("/events", response_model=StreamDecisionResponse)
async def score_event(
    payload: StreamEventRequest,
    processor: StreamProcessor = Depends(get_stream_processor),
):
    """Score one event against the live velocity state for its card."""
    try:
        event = TransactionEvent.from_dict(payload.model_dump())
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    decision = processor.process_one(event)
    return StreamDecisionResponse(**decision.to_dict())


@router.post("/events/batch", response_model=List[StreamDecisionResponse])
async def score_batch(
    payloads: List[StreamEventRequest],
    processor: StreamProcessor = Depends(get_stream_processor),
):
    """Score an ordered batch of events (stream replay / backfill).

    The batch is atomic: every payload is validated *before* any event
    is scored, so a bad event late in the batch cannot leave the earlier
    events half-applied to the velocity state while the caller sees a
    422 and retries the whole batch (double-counting them).
    """
    if len(payloads) > MAX_BATCH_EVENTS:
        raise HTTPException(
            status_code=422,
            detail=f"batch of {len(payloads)} events exceeds the {MAX_BATCH_EVENTS}-event limit",
        )
    events = []
    for payload in payloads:
        try:
            events.append(TransactionEvent.from_dict(payload.model_dump()))
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    return [
        StreamDecisionResponse(**processor.process_one(event).to_dict())
        for event in events
    ]


@router.get("/alerts")
async def recent_alerts(
    limit: int = 50,
    processor: StreamProcessor = Depends(get_stream_processor),
):
    """Most recent alert decisions, newest last."""
    return [d.to_dict() for d in processor.recent_alerts(limit=limit)]


@router.get("/stats")
async def stream_stats(processor: StreamProcessor = Depends(get_stream_processor)):
    """Processor counters for the life of this worker process."""
    stats = processor.stats.to_dict()
    stats["cards_tracked"] = processor.tracker.card_count()
    stats["queue_depth"] = processor.queue_depth()
    stats["alert_threshold"] = processor.alert_threshold
    return stats


# -- transaction-graph ring detection --------------------------------------
# A separate singleton from the scoring processor: the ring detector
# consumes *transfer* events (transaction_type "transfer"/"p2p", with
# merchant_id as the destination account) and reports money-mule rings
# -- strongly connected components cycling enough value in the window.
# Purchases never enter the graph, so this feed is independent of the
# scoring feed by design.

_detector: Optional[RingDetector] = None


def get_ring_detector() -> RingDetector:
    """Return the process-wide ring detector (created on first use)."""
    global _detector
    if _detector is None:
        _detector = RingDetector()
    return _detector


def reset_ring_detector() -> None:
    """Drop the singleton (tests, controlled restarts)."""
    global _detector
    _detector = None


@router.post("/graph/events")
async def graph_events(
    payloads: List[StreamEventRequest],
    detector: RingDetector = Depends(get_ring_detector),
):
    """Feed transfer events to the graph; returns the current rings.

    Non-transfer events are accepted and ignored by the graph (they are
    not account-to-account hops), so a producer can forward its whole
    stream without pre-filtering.
    """
    if len(payloads) > MAX_BATCH_EVENTS:
        raise HTTPException(
            status_code=422,
            detail=f"batch of {len(payloads)} events exceeds the {MAX_BATCH_EVENTS}-event limit",
        )
    events = []
    for payload in payloads:
        try:
            events.append(TransactionEvent.from_dict(payload.model_dump()))
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    rings: list = []
    for event in events:
        rings = detector.observe(event)
    return {
        "edges": detector.edge_count(),
        "rings": [r.to_dict() for r in rings],
    }


@router.get("/graph/rings")
async def graph_rings(detector: RingDetector = Depends(get_ring_detector)):
    """Rings detected over the transfers currently inside the window."""
    return {
        "edges": detector.edge_count(),
        "rings": [r.to_dict() for r in detector.rings()],
    }


@router.post("/graph/reset")
async def graph_reset(detector: RingDetector = Depends(get_ring_detector)):
    """Clear the graph (new analysis window)."""
    detector.reset()
    return {"edges": 0, "rings": []}
