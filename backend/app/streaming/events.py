"""Transaction event schema for the streaming scoring path.

An event is the streaming counterpart of the ``Transaction`` database row:
the same fields, but timestamped with event time (epoch seconds) so stream
replays are deterministic, and validated cheaply at the edge of the stream
(bad events are rejected before they can pollute velocity state).
"""
from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional


#: How far ahead of wall-clock time an event timestamp may be before
#: :meth:`TransactionEvent.from_dict` rejects it. Event time drives the
#: velocity windows, and eviction is relative to the *newest* event a
#: card has seen: a single event dated far in the future (clock bug,
#: hostile producer) would evict the card's entire real history and pin
#: the buffer so every subsequent genuine event is evicted on arrival.
#: Fifteen minutes absorbs any sane producer clock skew.
MAX_FUTURE_SKEW_SECONDS = 900.0


@dataclass(frozen=True)
class TransactionEvent:
    """One card transaction as it arrives on the stream.

    ``timestamp`` is epoch seconds (event time). All velocity windows are
    measured relative to it, so an out-of-order or replayed stream produces
    exactly the same features as the original.
    """

    card_id: str
    user_id: str
    amount: float
    merchant_id: str
    merchant_category: str
    timestamp: float
    currency: str = "USD"
    transaction_type: str = "purchase"
    location_country: str = "US"
    location_city: Optional[str] = None
    ip_address: Optional[str] = None
    device_id: Optional[str] = None
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def __post_init__(self) -> None:
        if not self.card_id:
            raise ValueError("card_id is required")
        if not self.user_id:
            raise ValueError("user_id is required")
        if not math.isfinite(self.amount) or self.amount <= 0:
            raise ValueError("amount must be a positive finite number")
        if not math.isfinite(self.timestamp) or self.timestamp <= 0:
            raise ValueError("timestamp must be a positive epoch value")

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "TransactionEvent":
        """Build an event from a JSON-style payload (API or queue message).

        Accepts ``timestamp`` as epoch seconds or as an ISO-8601 string so
        producers in other languages can emit either form.
        """
        ts = payload.get("timestamp")
        if ts is None:
            ts = datetime.now(timezone.utc).timestamp()
        elif isinstance(ts, str):
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        if float(ts) > datetime.now(timezone.utc).timestamp() + MAX_FUTURE_SKEW_SECONDS:
            raise ValueError(
                "timestamp is too far in the future; refusing to let one "
                "event poison the card's velocity state"
            )
        return cls(
            card_id=str(payload["card_id"]),
            user_id=str(payload["user_id"]),
            amount=float(payload["amount"]),
            merchant_id=str(payload.get("merchant_id", "unknown")),
            merchant_category=str(payload.get("merchant_category", "unknown")),
            timestamp=float(ts),
            currency=str(payload.get("currency", "USD")),
            transaction_type=str(payload.get("transaction_type", "purchase")),
            location_country=str(payload.get("location_country", "US")),
            location_city=payload.get("location_city"),
            ip_address=payload.get("ip_address"),
            device_id=payload.get("device_id"),
            event_id=str(payload.get("event_id") or uuid.uuid4()),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialise back to a JSON-compatible dict (for Redis Streams)."""
        return {
            "event_id": self.event_id,
            "card_id": self.card_id,
            "user_id": self.user_id,
            "amount": self.amount,
            "merchant_id": self.merchant_id,
            "merchant_category": self.merchant_category,
            "timestamp": self.timestamp,
            "currency": self.currency,
            "transaction_type": self.transaction_type,
            "location_country": self.location_country,
            "location_city": self.location_city,
            "ip_address": self.ip_address,
            "device_id": self.device_id,
        }
