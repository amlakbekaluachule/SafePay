"""Per-card sliding-window velocity features.

Velocity features answer the questions a single transaction cannot: *how
fast is this card moving, and is anything about its context changing?* The
classic fraud patterns are all velocity patterns:

- **Card testing** -- dozens of tiny authorisations in a minute after a
  breach, probing which cards are live.
- **Bust-out / burst spend** -- a quiet card suddenly moving large sums
  inside an hour.
- **Account takeover** -- same card, new device, new IP, new country,
  minutes after a password change.

:class:`VelocityTracker` keeps, per card, the events inside the longest
window (24 h) in timestamp order and derives every shorter window from
that single sorted buffer, so all windows are mutually consistent by
construction. Features are computed *including* the current event (the
convention used by most production feature stores: the count answers "how
many transactions in the last hour including this one?").
"""
from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from app.streaming.events import TransactionEvent

#: Window name -> length in seconds. The 24 h window is the state horizon:
#: events older than that (relative to the newest event seen for the card)
#: are evicted and no longer influence any feature.
WINDOWS: Dict[str, int] = {
    "1m": 60,
    "10m": 600,
    "1h": 3600,
    "24h": 86400,
}

MAX_WINDOW_SECONDS = max(WINDOWS.values())


@dataclass
class VelocityFeatures:
    """Velocity snapshot for one event, computed including that event."""

    txn_count_1m: int = 0
    txn_count_10m: int = 0
    txn_count_1h: int = 0
    txn_count_24h: int = 0
    amount_sum_1m: float = 0.0
    amount_sum_10m: float = 0.0
    amount_sum_1h: float = 0.0
    amount_sum_24h: float = 0.0
    amount_max_24h: float = 0.0
    unique_devices_24h: int = 0
    unique_ips_24h: int = 0
    unique_merchants_24h: int = 0
    unique_countries_24h: int = 0
    device_changed: bool = False
    ip_changed: bool = False
    country_changed: bool = False
    is_new_device: bool = False
    is_new_ip: bool = False
    has_device: bool = False
    has_ip: bool = False
    seconds_since_last_txn: float = -1.0
    amount_ratio_to_mean_24h: float = 1.0

    def to_dict(self) -> Dict[str, float]:
        """Flat numeric dict, suitable for a model feature vector."""
        return {
            "txn_count_1m": float(self.txn_count_1m),
            "txn_count_10m": float(self.txn_count_10m),
            "txn_count_1h": float(self.txn_count_1h),
            "txn_count_24h": float(self.txn_count_24h),
            "amount_sum_1m": self.amount_sum_1m,
            "amount_sum_10m": self.amount_sum_10m,
            "amount_sum_1h": self.amount_sum_1h,
            "amount_sum_24h": self.amount_sum_24h,
            "amount_max_24h": self.amount_max_24h,
            "unique_devices_24h": float(self.unique_devices_24h),
            "unique_ips_24h": float(self.unique_ips_24h),
            "unique_merchants_24h": float(self.unique_merchants_24h),
            "unique_countries_24h": float(self.unique_countries_24h),
            "device_changed": float(self.device_changed),
            "ip_changed": float(self.ip_changed),
            "country_changed": float(self.country_changed),
            "is_new_device": float(self.is_new_device),
            "is_new_ip": float(self.is_new_ip),
            "has_device": float(self.has_device),
            "has_ip": float(self.has_ip),
            "seconds_since_last_txn": self.seconds_since_last_txn,
            "amount_ratio_to_mean_24h": self.amount_ratio_to_mean_24h,
        }


@dataclass
class _CardState:
    """Sorted event buffer for one card (timestamps ascending)."""

    timestamps: List[float] = field(default_factory=list)
    events: List[TransactionEvent] = field(default_factory=list)
    #: event_id -> event, for idempotent handling of redeliveries. The
    #: streaming transports are at-least-once (a Redis consumer that dies
    #: after scoring but before acking gets the entry again); without
    #: dedup a redelivered event would be counted twice in every window.
    event_ids: Dict[str, TransactionEvent] = field(default_factory=dict)

    def insert(self, event: TransactionEvent) -> int:
        idx = bisect.bisect_right(self.timestamps, event.timestamp)
        self.timestamps.insert(idx, event.timestamp)
        self.events.insert(idx, event)
        self.event_ids[event.event_id] = event
        return idx

    def evict_before(self, cutoff: float) -> None:
        idx = bisect.bisect_left(self.timestamps, cutoff)
        if idx:
            for evicted in self.events[:idx]:
                self.event_ids.pop(evicted.event_id, None)
            del self.timestamps[:idx]
            del self.events[:idx]

    def window(self, now: float, span: int) -> List[TransactionEvent]:
        # Half-open (now - span, now]: an event exactly `span` seconds old
        # has aged out. This is the standard sliding-window convention and
        # keeps adjacent windows from double-counting boundary events.
        lo = bisect.bisect_right(self.timestamps, now - span)
        hi = bisect.bisect_right(self.timestamps, now)
        return self.events[lo:hi]


class VelocityTracker:
    """Maintains sliding-window state for every card on the stream.

    The tracker is deliberately transport-agnostic: the in-process
    processor, the Redis consumer and the tests all drive the same
    :meth:`observe` entry point, so features cannot drift between the
    offline replay used for validation and the live path.
    """

    def __init__(self, max_window_seconds: int = MAX_WINDOW_SECONDS) -> None:
        self._max_window = max_window_seconds
        self._cards: Dict[str, _CardState] = {}
        # The tracker is shared by the async stream worker and the sync
        # API endpoints (which FastAPI runs in a threadpool). Buffer
        # mutation is a two-list insert; without a lock, interleaved
        # inserts can misalign the parallel timestamps/events lists and
        # corrupt every feature computed from them. One lock for the
        # whole tracker keeps observe/peek/reset atomic; contention is
        # negligible at fraud-stream rates (an observe is microseconds).
        self._lock = threading.RLock()

    # -- state management -------------------------------------------------
    def card_count(self) -> int:
        """Number of cards with live (non-evicted) state."""
        with self._lock:
            return len(self._cards)

    def reset(self, card_id: Optional[str] = None) -> None:
        """Drop state for one card, or for all cards when omitted."""
        with self._lock:
            if card_id is None:
                self._cards.clear()
            else:
                self._cards.pop(card_id, None)

    # -- feature computation ----------------------------------------------
    def observe(self, event: TransactionEvent) -> VelocityFeatures:
        """Record ``event`` and return its velocity features.

        The event is inserted in timestamp order (out-of-order arrivals
        within the 24 h horizon are handled correctly), state older than
        the horizon relative to the card's newest event is evicted, and
        features are computed including the new event.

        Observation is idempotent on ``event_id``: re-observing an event
        that is already in the window (an at-least-once redelivery)
        returns the features of the original observation and does not
        count the event twice.
        """
        with self._lock:
            state = self._cards.setdefault(event.card_id, _CardState())
            existing = state.event_ids.get(event.event_id)
            if existing is not None:
                return self._features(state, existing)
            state.insert(event)
            newest = state.timestamps[-1]
            state.evict_before(newest - self._max_window)
            return self._features(state, event)

    def peek(self, event: TransactionEvent) -> VelocityFeatures:
        """Features ``event`` *would* have, without mutating state.

        Used by the rule-tuning sandbox: replaying history must not leak
        replayed events into the live tracker's state.
        """
        with self._lock:
            state = self._cards.get(event.card_id)
            if state is None:
                probe = _CardState()
                probe.insert(event)
                return self._features(probe, event)
            probe = _CardState(
                timestamps=list(state.timestamps), events=list(state.events)
            )
            probe.insert(event)
            return self._features(probe, event)

    # -- internals ----------------------------------------------------------
    def _features(self, state: _CardState, event: TransactionEvent) -> VelocityFeatures:
        now = event.timestamp
        feats = VelocityFeatures()
        feats.has_device = bool(event.device_id)
        feats.has_ip = bool(event.ip_address)

        for name, span in WINDOWS.items():
            win = state.window(now, span)
            count = len(win)
            total = sum(e.amount for e in win)
            setattr(feats, f"txn_count_{name}", count)
            setattr(feats, f"amount_sum_{name}", round(total, 2))

        day = state.window(now, WINDOWS["24h"])
        feats.amount_max_24h = max((e.amount for e in day), default=0.0)
        feats.unique_devices_24h = len({e.device_id for e in day if e.device_id})
        feats.unique_ips_24h = len({e.ip_address for e in day if e.ip_address})
        feats.unique_merchants_24h = len({e.merchant_id for e in day})
        feats.unique_countries_24h = len({e.location_country for e in day})

        # Context-change signals compare against the immediately preceding
        # event for the card (in event time), and against the whole day for
        # the "never seen before" signals.
        idx = bisect.bisect_right(state.timestamps, now) - 1
        # Find the position of *this* event: the last entry at its timestamp
        # may be a different event with the same timestamp; scan back for an
        # identity match, falling back to the positional index.
        pos = idx
        for j in range(idx, -1, -1):
            if state.events[j] is event:
                pos = j
                break
            if state.timestamps[j] < now:
                break
        if pos > 0:
            prev = state.events[pos - 1]
            feats.seconds_since_last_txn = float(now - prev.timestamp)
            feats.device_changed = bool(
                event.device_id and prev.device_id and event.device_id != prev.device_id
            )
            feats.ip_changed = bool(
                event.ip_address and prev.ip_address and event.ip_address != prev.ip_address
            )
            feats.country_changed = event.location_country != prev.location_country

        # "New" only makes sense against prior history: a card's first-ever
        # event is not flagged as arriving from a new device/IP. "Prior"
        # means earlier in *event time* and inside the day window: when an
        # event arrives out of order, events that happen after it must not
        # count as history it could have been compared against (the old
        # code scanned the whole day buffer, so a late-arriving event was
        # judged against its own future).
        day_start = bisect.bisect_right(state.timestamps, now - WINDOWS["24h"])
        prior = state.events[day_start:pos]
        has_prior = pos > 0
        feats.is_new_device = bool(
            has_prior
            and event.device_id
            and all(e.device_id != event.device_id for e in prior if e is not event)
        )
        feats.is_new_ip = bool(
            has_prior
            and event.ip_address
            and all(e.ip_address != event.ip_address for e in prior if e is not event)
        )

        if day:
            mean_amount = sum(e.amount for e in day) / len(day)
            if mean_amount > 0:
                feats.amount_ratio_to_mean_24h = round(event.amount / mean_amount, 4)
        return feats


def velocity_risk_score(features: VelocityFeatures) -> Tuple[float, Dict[str, float]]:
    """Transparent heuristic score from velocity features alone.

    This is *not* the XGBoost model and is never presented as one. It is the
    deterministic streaming rules layer: each signal contributes a
    documented weight, contributions are returned alongside the score so an
    analyst can see exactly why a stream alert fired. The score is squashed
    to [0, 1) with a saturating function so no single signal can pin it.
    """
    contributions: Dict[str, float] = {}

    def add(name: str, value: float) -> None:
        if value:
            contributions[name] = round(value, 4)

    # Burst behaviour: card testing and bust-out both light this up.
    add("burst_1m", 0.09 * max(0, features.txn_count_1m - 3))
    add("burst_10m", 0.05 * max(0, features.txn_count_10m - 8))
    add("burst_1h", 0.02 * max(0, features.txn_count_1h - 20))
    # Spend velocity relative to the card's own day.
    if features.amount_sum_1h >= 5000:
        add("spend_1h", 0.25)
    elif features.amount_sum_1h >= 2000:
        add("spend_1h", 0.12)
    if features.amount_ratio_to_mean_24h >= 5:
        add("amount_spike", 0.18)
    elif features.amount_ratio_to_mean_24h >= 3:
        add("amount_spike", 0.08)
    # Context changes: the account-takeover signature.
    if features.device_changed:
        add("device_changed", 0.15)
    if features.ip_changed:
        add("ip_changed", 0.10)
    if features.country_changed:
        add("country_changed", 0.15)
    if features.is_new_device:
        add("new_device", 0.08)
    if features.unique_countries_24h >= 3:
        add("country_hopping", 0.15)
    if features.unique_devices_24h >= 4:
        add("device_hopping", 0.12)

    # Protective signals: evidence *for* the cardholder, entered as
    # negative contributions. They make the contribution set signed —
    # an explanation can show risk and reassurance in one ledger that
    # still sums to the score — and they keep a long-established card
    # behaving normally from drifting toward the alert line on volume
    # alone. Each requires an established history so a fresh card earns
    # no reassurance it has not built up.
    if (
        features.has_device
        and not features.is_new_device
        and not features.device_changed
        and features.unique_devices_24h == 1
        and features.txn_count_24h >= 4
    ):
        add("known_device", -0.06)
    if features.txn_count_24h >= 5 and 0.5 <= features.amount_ratio_to_mean_24h <= 2.0:
        add("typical_amount", -0.05)
    if (
        features.txn_count_24h >= 4
        and features.unique_countries_24h == 1
        and not features.country_changed
        and not features.ip_changed
    ):
        add("steady_context", -0.04)

    # Protective signals can outweigh risk signals on a quiet card;
    # the raw weight is floored at zero so the score stays in [0, 1).
    raw = max(0.0, sum(contributions.values()))
    score = raw / (1.0 + raw)  # saturating squash to [0, 1)
    return round(score, 4), contributions
