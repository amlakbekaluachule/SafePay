"""Tests for shadow-mode rule evaluation (app/cases/shadow_rules.py).

The core contract: the shadow set can be as aggressive as it likes --
the decisions returned to callers are the active set's, bit for bit.
The comparison report then has to account for every disagreement:
agreement rate, would-block / would-miss deltas, and per-rule deltas
that sum back to the records.
"""
import pytest
from fastapi.testclient import TestClient

from app.cases.rules import Rule, RuleSet, default_ruleset
from app.cases.shadow_rules import ShadowRuleEvaluator
from app.main import app


def active_set():
    return RuleSet(
        name="active",
        alert_threshold=0.5,
        rules=[Rule("burst", "txn_count_1m", ">", 10.0, 1.2)],
    )


def shadow_set():
    # More aggressive: lower burst bar plus a spend rule the active
    # set does not have at all.
    return RuleSet(
        name="shadow",
        alert_threshold=0.5,
        rules=[
            Rule("burst", "txn_count_1m", ">", 5.0, 1.2),
            Rule("big_spend", "amount_sum_1h", ">=", 2000.0, 1.1),
        ],
    )


SNAPSHOTS = [
    {"txn_count_1m": 3.0, "amount_sum_1h": 100.0},    # both clear
    {"txn_count_1m": 15.0, "amount_sum_1h": 100.0},   # both alert (burst)
    {"txn_count_1m": 7.0, "amount_sum_1h": 100.0},    # shadow only (lower bar)
    {"txn_count_1m": 2.0, "amount_sum_1h": 3000.0},   # shadow only (big_spend)
]


def test_shadow_never_changes_the_returned_decision():
    evaluator = ShadowRuleEvaluator(active=active_set(), shadow=shadow_set())
    active = active_set()
    for snap in SNAPSHOTS:
        score, contributions = evaluator.evaluate(snap)
        expected_score, expected_contrib = active.score(snap)
        assert score == expected_score
        assert contributions == expected_contrib


def test_comparison_report_accounts_for_every_event():
    evaluator = ShadowRuleEvaluator(active=active_set(), shadow=shadow_set())
    evaluator.evaluate_batch(SNAPSHOTS)
    report = evaluator.comparison_report()
    assert report.n == 4
    assert report.both_clear == 1
    assert report.both_alert == 1
    assert report.would_block == 2
    assert report.would_miss == 0
    assert report.agreement_rate == 0.5
    assert report.mean_abs_score_gap > 0


def test_per_rule_deltas_identify_the_driving_rules():
    evaluator = ShadowRuleEvaluator(active=active_set(), shadow=shadow_set())
    evaluator.evaluate_batch(SNAPSHOTS)
    report = evaluator.comparison_report()
    by_name = {d.name: d for d in report.rule_deltas}
    assert set(by_name) == {"burst", "big_spend"}
    # burst fired once under active (15/min), 3x under shadow (7, 15 + ... )
    assert by_name["burst"].active_fires == 1
    assert by_name["burst"].shadow_fires == 2
    assert by_name["burst"].delta == 1
    # big_spend exists only in the shadow set and fired once.
    assert by_name["big_spend"].in_active is False
    assert by_name["big_spend"].in_shadow is True
    assert by_name["big_spend"].shadow_fires == 1


def test_identical_shadow_agrees_fully():
    evaluator = ShadowRuleEvaluator(active=default_ruleset(), shadow=default_ruleset())
    evaluator.evaluate_batch(SNAPSHOTS)
    report = evaluator.comparison_report()
    assert report.agreement_rate == 1.0
    assert report.would_block == 0
    assert report.would_miss == 0
    assert report.mean_abs_score_gap == 0.0
    assert all(d.delta == 0 for d in report.rule_deltas)


def test_empty_report_is_zeroed_not_nan():
    evaluator = ShadowRuleEvaluator(active=active_set(), shadow=shadow_set())
    report = evaluator.comparison_report()
    assert report.n == 0
    assert report.agreement_rate == 0.0
    assert report.mean_abs_score_gap == 0.0


# -- API -----------------------------------------------------------------------

@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_shadow_endpoint_decisions_are_the_active_sets(client):
    payload = {
        "records": [{"id": f"r{i}", "features": s} for i, s in enumerate(SNAPSHOTS)],
        "active": active_set().to_dict(),
        "shadow": shadow_set().to_dict(),
    }
    r = client.post("/api/v1/cases/shadow/evaluate", json=payload)
    assert r.status_code == 200
    body = r.json()
    # Decisions follow the ACTIVE set: only snapshot 1 alerts.
    assert [d["is_alert"] for d in body["decisions"]] == [False, True, False, False]
    assert [d["shadow_would_alert"] for d in body["decisions"]] == [False, True, True, True]
    comparison = body["comparison"]
    assert comparison["n"] == 4
    assert comparison["would_block"] == 2
    assert comparison["agreement_rate"] == 0.5
    names = {d["name"] for d in comparison["rule_deltas"]}
    assert names == {"burst", "big_spend"}
