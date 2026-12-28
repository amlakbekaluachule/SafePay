"""Reproducible benchmark for the streaming scorer.

Generates a deterministic synthetic traffic mix (seeded RNG: many
cards, lognormal amounts, mostly-stable devices with occasional
context changes, plus an injected card-testing burst and a cross-card
spray so the device-graph layer does real work), pushes it through
``StreamProcessor.process_one`` — the full production path: velocity
features, device-graph features, rules scoring, explanation — and
reports throughput and per-event latency percentiles.

Usage:
    python scripts/benchmark_stream.py [--events 50000] [--seed 42]
                                       [--out ../../BENCHMARKS.md]

The numbers written to BENCHMARKS.md are whatever the machine running
the script actually measured; nothing is hard-coded.
"""
from __future__ import annotations

import argparse
import math
import platform
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.streaming.events import TransactionEvent  # noqa: E402
from app.streaming.processor import StreamProcessor  # noqa: E402

BASE_TS = 1_700_000_000.0


def percentile(sorted_values, q: float) -> float:
    """Nearest-rank percentile of an ascending-sorted sequence."""
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, math.ceil(q * len(sorted_values)) - 1))
    return sorted_values[idx]


def generate_events(n: int, seed: int) -> list:
    """Deterministic mixed traffic: ~92% ordinary, bursts and a spray."""
    rng = random.Random(seed)
    cards = [f"card-{i}" for i in range(200)]
    devices = {c: f"device-{i}" for i, c in enumerate(cards)}
    events = []
    t = 0.0
    for i in range(n):
        t += rng.expovariate(1.0 / 30.0)  # ~30 s mean inter-arrival
        card = rng.choice(cards)
        amount = max(1.0, rng.lognormvariate(3.8, 0.9))
        device = devices[card]
        ip = "192.0.2.1"
        country = "US"
        if rng.random() < 0.02:  # context-change flavour
            device = f"roaming-{rng.randint(1, 500)}"
            ip = "198.51.100.7"
            country = rng.choice(["GB", "FR", "CA"])
        events.append(TransactionEvent(
            card_id=card, user_id=f"user-{card}", amount=round(amount, 2),
            merchant_id=f"m-{rng.randint(1, 40)}", merchant_category="retail",
            timestamp=BASE_TS + t, device_id=device, ip_address=ip,
            location_country=country,
        ))
    # Injected card-testing burst (one card) at a fixed position.
    burst_at = n // 3
    for j in range(25):
        events.insert(burst_at + j, TransactionEvent(
            card_id="card-burst", user_id="user-burst", amount=1.0,
            merchant_id="m-1", merchant_category="retail",
            timestamp=BASE_TS + 5000.0 + j * 2.0, device_id="burst-device",
            ip_address="203.0.113.9", location_country="US",
        ))
    # Injected cross-card spray (one device, many cards).
    spray_at = 2 * n // 3
    k = 0
    for _round in range(6):
        for c in range(5):
            events.insert(spray_at + k, TransactionEvent(
                card_id=f"spray-{c}", user_id="user-spray", amount=1.0,
                merchant_id="m-2", merchant_category="retail",
                timestamp=BASE_TS + 9000.0 + k * 2.0,
                device_id="spray-device", ip_address="203.0.113.66",
                location_country="US",
            ))
            k += 1
    return events


def run_benchmark(n: int, seed: int) -> dict:
    events = generate_events(n, seed)
    proc = StreamProcessor()
    latencies_ms = []
    started = time.perf_counter()
    for event in events:
        t0 = time.perf_counter()
        proc.process_one(event)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    wall_s = time.perf_counter() - started
    latencies_ms.sort()
    return {
        "events": len(events),
        "wall_s": wall_s,
        "throughput_per_s": len(events) / wall_s if wall_s > 0 else 0.0,
        "p50_ms": percentile(latencies_ms, 0.50),
        "p95_ms": percentile(latencies_ms, 0.95),
        "p99_ms": percentile(latencies_ms, 0.99),
        "max_ms": latencies_ms[-1] if latencies_ms else 0.0,
        "alerts": proc.stats.alerts,
        "cards_tracked": proc.tracker.card_count(),
        "devices_tracked": proc.device_tracker.device_count(),
        "errors": proc.stats.errors,
    }


def render_markdown(result: dict, seed: int) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""# SafePay streaming scorer — benchmark

Measured with `backend/scripts/benchmark_stream.py` on {now}.
The benchmark drives the full production scoring path
(`StreamProcessor.process_one`: per-card velocity features,
device-graph features, rules scoring, explanation) over a
deterministic synthetic traffic mix: 200 ordinary cards with
lognormal amounts and stable devices, ~2% context-change events, one
injected 25-event card-testing burst, and one injected 30-event
cross-card device spray.

| Metric | Value |
| --- | --- |
| Events scored | {result['events']:,} |
| Seed | {seed} |
| Wall time | {result['wall_s']:.2f} s |
| Throughput | {result['throughput_per_s']:,.0f} events/s |
| Latency p50 | {result['p50_ms']:.3f} ms |
| Latency p95 | {result['p95_ms']:.3f} ms |
| Latency p99 | {result['p99_ms']:.3f} ms |
| Latency max | {result['max_ms']:.3f} ms |
| Alerts raised | {result['alerts']} |
| Cards tracked | {result['cards_tracked']} |
| Devices tracked | {result['devices_tracked']} |
| Scoring errors | {result['errors']} |

Environment: Python {platform.python_version()} on
{platform.system()} {platform.machine()}. Numbers are single-run
measurements in that environment — re-run the script to reproduce;
expect variance between machines, not between runs on one machine
(the traffic mix itself is seeded and identical every run).
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=50_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "BENCHMARKS.md",
    )
    args = parser.parse_args()
    result = run_benchmark(args.events, args.seed)
    args.out.write_text(render_markdown(result, args.seed))
    print(
        f"{result['events']:,} events in {result['wall_s']:.2f}s "
        f"({result['throughput_per_s']:,.0f}/s), p50 {result['p50_ms']:.3f} ms, "
        f"p95 {result['p95_ms']:.3f} ms, p99 {result['p99_ms']:.3f} ms "
        f"-> {args.out}"
    )


if __name__ == "__main__":
    main()
