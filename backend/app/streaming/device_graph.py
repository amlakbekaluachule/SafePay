"""Cross-card device-graph velocity: the countermeasure to spray attacks.

The per-card velocity layer has a structural blind spot: it reasons
about one card at a time. An attacker who spreads activity across many
cards — card-testing with five cards at five probes each, a bust-out
split over a wallet of stolen cards — keeps every individual card under
every per-card threshold while the *device* (or IP) behind them is
moving at full attack speed. Fraud rings reuse infrastructure even
when they rotate cards, so the device is the natural join key.

:class:`DeviceVelocityTracker` mirrors the per-card tracker's design
(sorted per-key buffers, half-open windows, event-time semantics,
idempotent on event_id, thread-safe) but keys state by ``device_id``
and tracks the card fan-out explicitly. :func:`device_risk_contributions`
turns those features into signed raw contributions in the same ledger
as the per-card rules, so the explanation engine decomposes the
combined score without special cases.

Events without a device_id are invisible to this layer (there is no
graph to join on); the per-card rules still apply to them.
"""
from __future__ import annotations

import bisect
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.streaming.events import TransactionEvent
from app.streaming.velocity import WINDOWS

SPRAY_MIN_CARDS = 3


@dataclass
class DeviceFeatures:
    """Velocity snapshot for one device, computed including the event."""

    txn_count_1m: int = 0
    txn_count_10m: int = 0
    txn_count_1h: int = 0
    txn_count_24h: int = 0
    amount_sum_1h: float = 0.0
    unique_cards_1h: int = 0
    unique_cards_24h: int = 0

    def to_dict(self) -> Dict[str, float]:
        return {
            "device_txn_count_1m": float(self.txn_count_1m),
            "device_txn_count_10m": float(self.txn_count_10m),
            "device_txn_count_1h": float(self.txn_count_1h),
            "device_txn_count_24h": float(self.txn_count_24h),
            "device_amount_sum_1h": self.amount_sum_1h,
            "device_unique_cards_1h": float(self.unique_cards_1h),
            "device_unique_cards_24h": float(self.unique_cards_24h),
        }


@dataclass
class _DeviceState:
    timestamps: List[float] = field(default_factory=list)
    events: List[TransactionEvent] = field(default_factory=list)
    event_ids: Dict[str, TransactionEvent] = field(default_factory=dict)

    def insert(self, event: TransactionEvent) -> None:
        idx = bisect.bisect_right(self.timestamps, event.timestamp)
        self.timestamps.insert(idx, event.timestamp)
        self.events.insert(idx, event)
        self.event_ids[event.event_id] = event

    def evict_before(self, cutoff: float) -> None:
        idx = bisect.bisect_left(self.timestamps, cutoff)
        if idx:
            for evicted in self.events[:idx]:
                self.event_ids.pop(evicted.event_id, None)
            del self.timestamps[:idx]
            del self.events[:idx]

    def window(self, now: float, span: int) -> List[TransactionEvent]:
        lo = bisect.bisect_right(self.timestamps, now - span)
        hi = bisect.bisect_right(self.timestamps, now)
        return self.events[lo:hi]


class DeviceVelocityTracker:
    """Sliding-window velocity state keyed by device, across all cards."""

    def __init__(self, max_window_seconds: int = WINDOWS["24h"]) -> None:
        self._max_window = max_window_seconds
        self._devices: Dict[str, _DeviceState] = {}
        self._lock = threading.RLock()

    def device_count(self) -> int:
        with self._lock:
            return len(self._devices)

    def reset(self) -> None:
        with self._lock:
            self._devices.clear()

    def observe(self, event: TransactionEvent) -> DeviceFeatures:
        """Record ``event`` under its device and return device features.

        Idempotent on event_id, exactly like the per-card tracker.
        Events with no device_id return an empty feature set.
        """
        if not event.device_id:
            return DeviceFeatures()
        with self._lock:
            state = self._devices.setdefault(event.device_id, _DeviceState())
            if event.event_id not in state.event_ids:
                state.insert(event)
                newest = state.timestamps[-1]
                state.evict_before(newest - self._max_window)
            return self._features(state, event)

    def _features(self, state: _DeviceState, event: TransactionEvent) -> DeviceFeatures:
        now = event.timestamp
        feats = DeviceFeatures()
        for name, span in WINDOWS.items():
            win = state.window(now, span)
            setattr(feats, f"txn_count_{name}", len(win))
            if name == "1h":
                feats.amount_sum_1h = round(sum(e.amount for e in win), 2)
                feats.unique_cards_1h = len({e.card_id for e in win})
            if name == "24h":
                feats.unique_cards_24h = len({e.card_id for e in win})
        return feats


def device_risk_contributions(features: DeviceFeatures) -> Dict[str, float]:
    """Signed raw contributions from device-graph features.

    Weights are deliberately in the same range as the per-card rules:
    the device layer corroborates, it does not shout over the card
    layer. A quiet household sharing one device (a couple of cards,
    ordinary volume) fires none of these.
    """
    contributions: Dict[str, float] = {}

    def add(name: str, value: float) -> None:
        if value:
            contributions[name] = round(value, 4)

    # The spray signature: one device fanning out over many cards fast.
    if features.unique_cards_1h >= 5:
        add("device_card_spray", 0.35)
    elif features.unique_cards_1h >= SPRAY_MIN_CARDS:
        add("device_card_spray", 0.20)
    # Aggregate burst: unremarkable per card, unmistakable per device.
    if features.txn_count_1m >= 20:
        add("device_burst", 0.40)
    elif features.txn_count_1m >= 12:
        add("device_burst", 0.25)
    # Cross-card bust-out: spend velocity no single card explains.
    if features.amount_sum_1h >= 25_000:
        add("device_spend_1h", 0.35)
    elif features.amount_sum_1h >= 10_000:
        add("device_spend_1h", 0.20)
    return contributions
