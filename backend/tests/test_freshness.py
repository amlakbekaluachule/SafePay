"""Tests for the point-in-time feature store + freshness guard.

Time is controlled throughout by a synthetic clock: no test sleeps,
and the staleness boundary is exercised to the second. The honesty
contract: a score must never silently rest on a stale feature -- it is
either computed without it (degrade mode, flag set) or not computed at
all (refuse mode).
"""
import pytest

from app.cases.rules import Rule, RuleSet
from app.streaming.freshness import (
    FreshnessMonitor,
    PointInTimeFeatureStore,
    StaleFeatureError,
    StoreScorer,
)


class FakeClock:
    def __init__(self, now=1_700_000_000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def ruleset():
    return RuleSet(
        name="fresh-test",
        alert_threshold=0.5,
        rules=[
            Rule("burst", "txn_count_1m", ">", 10.0, 1.2),
            Rule("spend", "amount_sum_1h", ">=", 5000.0, 1.1),
        ],
    )


def stocked_store(clock):
    store = PointInTimeFeatureStore()
    store.put("card-1", "txn_count_1m", 15.0, event_time=clock.now)
    store.put("card-1", "amount_sum_1h", 6000.0, event_time=clock.now)
    return store


# -- point-in-time correctness ----------------------------------------------

def test_as_of_returns_the_version_that_was_current_then():
    store = PointInTimeFeatureStore()
    store.put("card-1", "txn_count_1m", 2.0, event_time=100.0)
    store.put("card-1", "txn_count_1m", 9.0, event_time=200.0)
    assert store.get_as_of("card-1", "txn_count_1m", 150.0).value == 2.0
    assert store.get_as_of("card-1", "txn_count_1m", 200.0).value == 9.0
    assert store.get_as_of("card-1", "txn_count_1m", 50.0) is None


def test_snapshot_does_not_leak_future_values():
    store = PointInTimeFeatureStore()
    store.put("card-1", "txn_count_1m", 3.0, event_time=100.0)
    store.put("card-1", "amount_sum_1h", 9999.0, event_time=500.0)
    snap = store.snapshot_as_of("card-1", at_time=300.0)
    assert set(snap) == {"txn_count_1m"}  # the 500.0 version is invisible at 300


# -- freshness monitoring -----------------------------------------------------

def test_fresh_features_pass_and_stale_ones_are_named():
    clock = FakeClock()
    store = stocked_store(clock)
    monitor = FreshnessMonitor(max_age_seconds=300.0, clock=clock)
    assert monitor.check(store, "card-1").is_fresh
    clock.advance(301.0)
    report = monitor.check(store, "card-1")
    assert not report.is_fresh
    assert {s.feature for s in report.stale} == {"txn_count_1m", "amount_sum_1h"}
    assert all(s.age_seconds == pytest.approx(301.0) for s in report.stale)


def test_per_feature_age_limits_override_the_global_one():
    clock = FakeClock()
    store = stocked_store(clock)
    monitor = FreshnessMonitor(
        max_age_seconds=60.0,
        per_feature={"amount_sum_1h": 7200.0},  # hourly aggregate, slower cadence
        clock=clock,
    )
    clock.advance(600.0)
    report = monitor.check(store, "card-1")
    assert [s.feature for s in report.stale] == ["txn_count_1m"]


def test_missing_feature_is_reported_separately_from_stale():
    clock = FakeClock()
    store = stocked_store(clock)
    monitor = FreshnessMonitor(clock=clock)
    report = monitor.check(store, "card-1", features=["txn_count_1m", "never_seen"])
    assert report.missing == ["never_seen"]
    assert report.is_fresh  # missing is diagnosed, not conflated with stale


# -- the guard ------------------------------------------------------------------

def test_degrade_mode_drops_stale_features_and_flags_it():
    clock = FakeClock()
    store = stocked_store(clock)
    scorer = StoreScorer(
        store, ruleset(),
        monitor=FreshnessMonitor(max_age_seconds=300.0, clock=clock),
        mode="degrade",
    )
    fresh = scorer.score("card-1")
    assert fresh.degraded is False
    assert fresh.score >= 0.5  # both rules fire on fresh data

    clock.advance(3600.0)  # everything goes stale
    degraded = scorer.score("card-1")
    assert degraded.degraded is True
    assert degraded.dropped_features == ["amount_sum_1h", "txn_count_1m"] or \
        set(degraded.dropped_features) == {"txn_count_1m", "amount_sum_1h"}
    # With both features dropped the rules fail closed: score is zero,
    # NOT the stale-data score the fresh call produced.
    assert degraded.score == 0.0
    assert degraded.contributions == {}


def test_degrade_mode_keeps_fresh_features_scoring():
    clock = FakeClock()
    store = PointInTimeFeatureStore()
    store.put("card-1", "txn_count_1m", 15.0, event_time=clock.now)
    store.put("card-1", "amount_sum_1h", 6000.0, event_time=clock.now)
    scorer = StoreScorer(
        store, ruleset(),
        monitor=FreshnessMonitor(
            max_age_seconds=300.0,
            per_feature={"amount_sum_1h": 7200.0},
            clock=clock,
        ),
        mode="degrade",
    )
    clock.advance(600.0)  # count goes stale; the hourly sum stays fresh
    result = scorer.score("card-1")
    assert result.degraded is True
    assert result.dropped_features == ["txn_count_1m"]
    assert "spend" in result.contributions  # fresh feature still scores
    assert "burst" not in result.contributions


def test_refuse_mode_raises_instead_of_scoring_on_stale_data():
    clock = FakeClock()
    store = stocked_store(clock)
    scorer = StoreScorer(
        store, ruleset(),
        monitor=FreshnessMonitor(max_age_seconds=300.0, clock=clock),
        mode="refuse",
    )
    assert scorer.score("card-1").score > 0  # fresh: fine
    clock.advance(301.0)
    with pytest.raises(StaleFeatureError) as excinfo:
        scorer.score("card-1")
    assert {s.feature for s in excinfo.value.stale} == {"txn_count_1m", "amount_sum_1h"}


def test_scoring_as_of_a_past_instant_uses_past_freshness():
    clock = FakeClock()
    store = stocked_store(clock)
    scorer = StoreScorer(
        store, ruleset(),
        monitor=FreshnessMonitor(max_age_seconds=300.0, clock=clock),
        mode="refuse",
    )
    clock.advance(10_000.0)  # wall clock far ahead: live scoring would refuse
    past = scorer.score("card-1", at_time=1_700_000_000.0 + 60.0)
    assert past.score > 0  # at that instant the features were 60s old: fresh
    assert past.freshness.is_fresh
