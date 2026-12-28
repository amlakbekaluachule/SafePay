"""Tests for the score explanation engine.

The central property is the sum-check: the signed score-space
contributions must add back up to the score the rules layer produced,
on every scenario — otherwise the explanation is a story, not a
decomposition.
"""
import pytest

from app.monitoring.drift import DriftReport, FeatureDrift
from app.streaming.events import TransactionEvent
from app.streaming.explain import explain_score
from app.streaming.processor import StreamProcessor
from app.streaming.velocity import VelocityTracker, velocity_risk_score

BASE = 1_700_000_000.0


def ev(card="card-1", amount=50.0, t=0.0, **kw):
    return TransactionEvent(
        card_id=card,
        user_id=kw.pop("user_id", "user-1"),
        amount=amount,
        merchant_id=kw.pop("merchant_id", "m-1"),
        merchant_category=kw.pop("merchant_category", "retail"),
        timestamp=BASE + t,
        **kw,
    )


def features_for(events):
    tracker = VelocityTracker()
    feats = None
    for e in events:
        feats = tracker.observe(e)
    return feats


def scenarios():
    quiet = [ev(t=0, device_id="phone", ip_address="1.1.1.1")]
    burst = [ev(amount=1.0, t=i * 2.0) for i in range(25)]
    takeover = [
        ev(t=0, device_id="phone", ip_address="1.1.1.1", location_country="US"),
        ev(amount=2500.0, t=120, device_id="unknown-pc", ip_address="9.9.9.9",
           location_country="RU"),
    ]
    established = [
        ev(amount=50.0, t=i * 600.0, device_id="phone", ip_address="1.1.1.1")
        for i in range(8)
    ]
    mixed = established + [
        ev(amount=50.0, t=4800.0 + i * 5.0, device_id="phone",
           ip_address="1.1.1.1")
        for i in range(5)
    ]
    return {"quiet": quiet, "burst": burst, "takeover": takeover,
            "established": established, "mixed": mixed}


@pytest.mark.parametrize("name", ["quiet", "burst", "takeover", "established", "mixed"])
def test_contributions_sum_to_the_score(name):
    feats = features_for(scenarios()[name])
    score, _ = velocity_risk_score(feats)
    explanation = explain_score(feats)
    assert explanation.score == score
    total = sum(s.score_contribution for s in explanation.signals)
    raw_total = max(0.0, explanation.raw_score)
    unrounded = raw_total / (1.0 + raw_total) if raw_total > 0 else 0.0
    assert total == pytest.approx(unrounded, abs=1e-9)
    # And the unrounded score is the reported score before rounding.
    assert abs(total - score) <= 5e-5 + 1e-9


def test_signals_are_signed_and_sorted():
    feats = features_for(scenarios()["mixed"])
    explanation = explain_score(feats)
    magnitudes = [abs(s.score_contribution) for s in explanation.signals]
    assert magnitudes == sorted(magnitudes, reverse=True)
    by_name = {s.name: s for s in explanation.signals}
    assert by_name["burst_1m"].direction == "increases_risk"
    assert by_name["burst_1m"].score_contribution > 0
    assert by_name["known_device"].direction == "reduces_risk"
    assert by_name["known_device"].score_contribution < 0
    assert explanation.protective  # the offsets are visible, not hidden


def test_takeover_explanation_names_the_context_signals():
    feats = features_for(scenarios()["takeover"])
    explanation = explain_score(feats)
    top_names = [s.name for s in explanation.top(3)]
    assert "device_changed" in top_names or "country_changed" in top_names
    assert "account takeover" not in explanation.summary.lower()  # no invented labels
    assert explanation.summary  # but there is a readable summary
    details = " ".join(s.detail for s in explanation.signals)
    assert "device differs" in details


def test_quiet_card_explains_itself_as_normal():
    feats = features_for(scenarios()["quiet"])
    explanation = explain_score(feats)
    assert explanation.score == 0.0
    assert explanation.signals == []
    assert "normal pattern" in explanation.summary


def test_drift_annotates_but_never_reweights():
    feats = features_for(scenarios()["takeover"])
    report = DriftReport(features=[
        FeatureDrift(feature="amount", psi=0.31, ks_statistic=0.2,
                     ks_p_value=0.001, reference_mean=100.0,
                     current_mean=900.0, status="alert"),
        FeatureDrift(feature="hour", psi=0.02, ks_statistic=0.01,
                     ks_p_value=0.5, reference_mean=12.0,
                     current_mean=12.4, status="ok"),
    ])
    plain = explain_score(feats)
    drifted = explain_score(feats, drift_report=report)
    assert drifted.score == plain.score
    assert [s.score_contribution for s in drifted.signals] == [
        s.score_contribution for s in plain.signals
    ]
    assert any("amount" in note and "0.310" in note for note in drifted.drift_notes)
    amount_signals = [s for s in drifted.signals if s.category == "amount"]
    assert amount_signals and "drifting" in amount_signals[0].detail


def test_processor_attaches_explanation_for_default_scorer_only():
    proc = StreamProcessor()
    decision = proc.process_one(ev(amount=2500.0, t=0, device_id="x"))
    assert decision.explanation is not None
    total = sum(
        s["score_contribution"] for s in decision.explanation["signals"]
    )
    assert total == pytest.approx(decision.probability, abs=1e-3)

    custom = StreamProcessor(scorer=lambda e, f: 0.42)
    decision = custom.process_one(ev())
    assert decision.explanation is None  # never misattribute a custom score
