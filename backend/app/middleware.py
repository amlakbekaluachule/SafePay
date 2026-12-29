"""Cross-cutting HTTP middleware: request IDs, access logging, rate limiting.

The API is stateless (all state lives in PostgreSQL), so replicas can be
added freely behind a load balancer. The rate limiter here is a per-process
token bucket keyed by client IP — a safety valve for a single instance.
For a fleet-wide limit, enforce at the gateway or with a shared Redis
counter as well (see docs/SCALING.md).
"""
import logging
import threading
import time
import uuid
from collections import defaultdict

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings

logger = logging.getLogger("safepay.http")

# Health probes must never be throttled (load balancers poll them).
_RATE_LIMIT_EXEMPT_SUFFIXES = ("/health/", "/health/ready")

#: Cap on per-IP buckets held in memory. The bucket dict is keyed by
#: client IP, and IPs are attacker-controlled (rotating source addresses,
#: spoofed forwarding headers at a misconfigured edge): without a bound,
#: every distinct IP adds a permanent entry and the limiter itself
#: becomes a memory-exhaustion vector. Buckets that have fully refilled
#: are indistinguishable from a never-seen client, so they are pruned
#: first; only if every tracked client is still active are the
#: least-recently-seen buckets evicted.
MAX_TRACKED_CLIENTS = 10_000


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach/propagate X-Request-ID and log one line per request."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
        logger.info(
            "request_id=%s method=%s path=%s status=%s duration_ms=%.1f",
            request_id, request.method, request.url.path,
            response.status_code, elapsed_ms,
        )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Token-bucket rate limit per client IP.

    Capacity is RATE_LIMIT_BURST, refilling at RATE_LIMIT_PER_MINUTE.
    Set RATE_LIMIT_PER_MINUTE=0 to disable (e.g. when a gateway already
    enforces limits). Responses carry X-RateLimit-* headers; throttled
    requests get 429 + Retry-After.
    """

    def __init__(self, app):
        super().__init__(app)
        self._lock = threading.Lock()
        self._buckets = defaultdict(lambda: [float(settings.RATE_LIMIT_BURST), time.monotonic()])

    def _prune(self, now: float, capacity: float, refill_per_sec: float) -> None:
        """Bound the bucket dict (caller holds the lock).

        First drop buckets that have fully refilled by ``now`` — a
        returning client gets exactly the fresh-client allowance either
        way, so this changes no limiting decision. If the dict is still
        at the cap (all clients genuinely active), evict the
        least-recently-updated buckets to make room for the new key.
        """
        if len(self._buckets) < MAX_TRACKED_CLIENTS:
            return
        stale = [
            key
            for key, (tokens, updated) in self._buckets.items()
            if tokens + (now - updated) * refill_per_sec >= capacity
        ]
        for key in stale:
            del self._buckets[key]
        overflow = len(self._buckets) - MAX_TRACKED_CLIENTS + 1
        if overflow > 0:
            by_age = sorted(self._buckets.items(), key=lambda kv: kv[1][1])
            for key, _ in by_age[:overflow]:
                del self._buckets[key]

    def _allow(self, key: str):
        capacity = float(settings.RATE_LIMIT_BURST)
        refill_per_sec = settings.RATE_LIMIT_PER_MINUTE / 60.0
        now = time.monotonic()
        with self._lock:
            if key not in self._buckets:
                self._prune(now, capacity, refill_per_sec)
            tokens, updated = self._buckets[key]
            tokens = min(capacity, tokens + (now - updated) * refill_per_sec)
            if tokens >= 1.0:
                self._buckets[key] = [tokens - 1.0, now]
                return True, tokens - 1.0, 0
            self._buckets[key] = [tokens, now]
            retry_after = max(1, int((1.0 - tokens) / refill_per_sec) + 1) if refill_per_sec else 60
            return False, tokens, retry_after

    async def dispatch(self, request: Request, call_next):
        if settings.RATE_LIMIT_PER_MINUTE <= 0 or request.url.path.endswith(_RATE_LIMIT_EXEMPT_SUFFIXES):
            return await call_next(request)
        client_ip = request.client.host if request.client else "unknown"
        allowed, remaining, retry_after = self._allow(client_ip)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded, retry later"},
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(settings.RATE_LIMIT_PER_MINUTE),
                    "X-RateLimit-Remaining": "0",
                },
            )
        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(settings.RATE_LIMIT_PER_MINUTE)
        response.headers["X-RateLimit-Remaining"] = str(int(remaining))
        return response
