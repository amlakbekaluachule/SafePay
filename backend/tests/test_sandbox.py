"""Unit tests for declarative rules and the replay sandbox (no API)."""
from app.cases.rules import Rule, RuleSet, default_ruleset
from app.cases.sandbox import ReplayRecord, compare_rulesets, replay
from app.streaming.events import TransactionEvent
from app.streaming.velocity import VelocityTracker, velocity_risk_score

BASE = 1_700_000_000.0


def test_rule_operators_and_missing_feature():
    r = Rule("x", "amount", ">", 100.0, 0.5)
    assert r.fires({"amount": 150.0})
    assert not r.fires({"amount": 50.0})
    assert not r.fires({})  # missing feature fails closed
    import pytest

    with pytest.raises(ValueError):
        Rule("bad", "amount", "!=", 1.0, 0.5)
    with pytest.raises(ValueError):
        Rule("bad", "amount", ">", 1.0, -0.5)


def test_ruleset_score_squashes_and_reports_contributions():
    rs = RuleSet("t", [Rule("a", "x", ">=", 1.0, 0.5), Rule("b", "y", ">=", 1.0, 0.5)])
    score, contrib = rs.score({"x": 1.0, "y": 0.0})
    assert contrib == {"a": 0.5}
    assert 0 < score < 0.5
    score2, _ = rs.score({"x": 1.0, "y": 1.0})
    assert score2 == 0.5  # raw 1.0 squashed


def test_ruleset_round_trip_through_dict():
    rs = default_ruleset()
    clone = RuleSet.from_dict(rs.to_dict())
    assert clone.name == rs.name
    assert len(clone.rules) == len(rs.rules)


def test_replay_counts_confusion_matrix():
    rs = RuleSet("t", [Rule("burst", "txn_count_1m", ">", 5.0, 2.0)], alert_threshold=0.5)
    records = [
        ReplayRecord({"txn_count_1m": 9.0}, 1),   # tp
        ReplayRecord({"txn_count_1m": 9.0}, 0),   # fp
        ReplayRecord({"txn_count_1m": 1.0}, 1),   # fn
        ReplayRecord({"txn_count_1m": 1.0}, 0),   # tn
    ]
    result = replay(records, rs)
    assert (result.tp, result.fp, result.fn, result.tn) == (1, 1, 1, 1)
    assert result.precision == 0.5 and result.recall == 0.5


def test_default_ruleset_agrees_with_live_scorer_on_burst_and_quiet():
    """The sandbox default must track the live velocity scorer's verdicts."""
    tracker = VelocityTracker()
    rules = default_ruleset()
    # Quiet stream: neither alerts.
    for i in range(5):
        f = tracker.observe(TransactionEvent(
            card_id="q", user_id="u", amount=30.0, merchant_id="m",
            merchant_category="retail", timestamp=BASE + i * 600.0,
            device_id="phone", ip_address="1.1.1.1"))
        live, _ = velocity_risk_score(f)
        assert live < 0.5 and not rules.is_alert(f.to_dict())
    # Card-testing burst: both alert by the end.
    tracker2 = VelocityTracker()
    live = sandbox = 0.0
    for i in range(25):
        f = tracker2.observe(TransactionEvent(
            card_id="b", user_id="u", amount=1.0, merchant_id="m",
            merchant_category="retail", timestamp=BASE + i * 2.0))
        live, _ = velocity_risk_score(f)
        sandbox, _ = rules.score(f.to_dict())
    assert live >= 0.5 and sandbox >= rules.alert_threshold


def test_compare_rulesets_counts_new_and_lost():
    records = [
        ReplayRecord({"txn_count_1m": 9.0}, 1),
        ReplayRecord({"txn_count_1m": 3.0}, 1),
        ReplayRecord({"txn_count_1m": 3.0}, 0),
    ]
    base = RuleSet("base", [Rule("b", "txn_count_1m", ">", 5.0, 2.0)])
    cand = RuleSet("cand", [Rule("b", "txn_count_1m", ">", 2.0, 2.0)])
    out = compare_rulesets(records, base, cand)
    assert out["new_catches"] == 1       # the count-3 fraud
    assert out["new_false_alerts"] == 1  # the count-3 legit
    assert out["lost_catches"] == 0
    assert out["delta"]["recall"] > 0
