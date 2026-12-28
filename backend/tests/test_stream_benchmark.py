"""Unit tests for the stream benchmark harness helpers."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_stream.py"
spec = importlib.util.spec_from_file_location("benchmark_stream", SCRIPT)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_percentile_nearest_rank():
    values = list(range(1, 101))
    assert bench.percentile(values, 0.50) == 50
    assert bench.percentile(values, 0.95) == 95
    assert bench.percentile(values, 0.99) == 99
    assert bench.percentile(values, 1.0) == 100
    assert bench.percentile([], 0.5) == 0.0


def test_generated_traffic_is_deterministic_and_mixed():
    a = bench.generate_events(1000, seed=7)
    b = bench.generate_events(1000, seed=7)
    shape = [(e.card_id, e.amount, e.timestamp, e.device_id) for e in a]
    assert shape == [(e.card_id, e.amount, e.timestamp, e.device_id) for e in b]
    assert len(a) == 1000 + 25 + 30  # burst + spray are injected
    cards = {e.card_id for e in a}
    assert "card-burst" in cards and "spray-0" in cards


def test_small_benchmark_run_scores_everything():
    result = bench.run_benchmark(500, seed=3)
    assert result["events"] == 500 + 55
    assert result["errors"] == 0
    assert result["throughput_per_s"] > 0
    assert result["alerts"] >= 1  # the injected patterns must alert
    assert result["p50_ms"] <= result["p95_ms"] <= result["p99_ms"]
