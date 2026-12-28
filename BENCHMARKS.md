# SafePay streaming scorer — benchmark

Measured with `backend/scripts/benchmark_stream.py` on 2026-12-28 15:14 UTC.
The benchmark drives the full production scoring path
(`StreamProcessor.process_one`: per-card velocity features,
device-graph features, rules scoring, explanation) over a
deterministic synthetic traffic mix: 200 ordinary cards with
lognormal amounts and stable devices, ~2% context-change events, one
injected 25-event card-testing burst, and one injected 30-event
cross-card device spray.

| Metric | Value |
| --- | --- |
| Events scored | 50,055 |
| Seed | 42 |
| Wall time | 5.42 s |
| Throughput | 9,239 events/s |
| Latency p50 | 0.066 ms |
| Latency p95 | 0.111 ms |
| Latency p99 | 0.177 ms |
| Latency max | 50.226 ms |
| Alerts raised | 19 |
| Cards tracked | 206 |
| Devices tracked | 638 |
| Scoring errors | 0 |

Environment: Python 3.12.3 on
Linux x86_64. Numbers are single-run
measurements in that environment — re-run the script to reproduce;
expect variance between machines, not between runs on one machine
(the traffic mix itself is seeded and identical every run).
