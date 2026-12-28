"""Adversarial robustness suite: evasion patterns vs. the rules stack.

Each test states an attacker's strategy, measures it against the
per-card rules alone, and then against the full processor (per-card +
device-graph layer). Where a countermeasure closes the hole, the test
asserts the alert. Where a gap honestly remains, the test pins the
current behaviour and says so — a suite that only contains victories
is marketing, not engineering.
"""
from app.streaming.events import TransactionEvent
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


def card_only_scores(events):
    """Score a stream with the per-card rules alone (no device layer)."""
    tracker = VelocityTracker()
    return [velocity_risk_score(tracker.observe(e))[0] for e in events]


def spray_stream(cards=5, probes_per_card=6):
    """Card-testing sprayed across cards from a single device.

    Per card this is 6 one-dollar probes in under a minute — a shrug.
    On the device it is 30 probes in under a minute — a breach probe.
    """
    events = []
    t = 0.0
    for _ in range(probes_per_card):
        for c in range(cards):
            events.append(
                ev(card=f"card-{c}", amount=1.0, t=t,
                   device_id="attacker-device", ip_address="203.0.113.66")
            )
            t += 2.0
    return events


def test_per_card_rules_alone_are_defeated_by_spray():
    scores = card_only_scores(spray_stream())
    assert max(scores) < 0.5  # the blind spot, documented


def test_device_graph_layer_catches_the_spray():
    proc = StreamProcessor()
    decisions = proc.process_many(spray_stream())
    alerts = [d for d in decisions if d.is_alert]
    assert alerts, "the combined stack must alert on a cross-card spray"
    last = decisions[-1]
    assert last.is_alert
    assert "device_card_spray" in last.contributions
    assert "device_burst" in last.contributions
    # The explanation still decomposes the combined score exactly.
    total = sum(
        s["score_contribution"] for s in last.explanation["signals"]
    )
    assert abs(total - last.probability) < 1e-3


def test_smurfing_is_elevated_but_still_sub_alert_known_gap():
    """Amount smurfing: 30 x $450 over an hour from one card/device.

    Every amount sits under the spend thresholds' intent and the
    amount ratio stays at 1.0 (all amounts identical), so per-event
    signals stay weak. The device layer adds its cross-card spend
    signal and lifts the score materially — but not over the alert
    line. This pins a known residual gap: smurfing at this scale is a
    case-aggregation problem (hourly cumulative review), not something
    per-event scoring should pretend to solve.
    """
    events = [
        ev(amount=450.0, t=i * 110.0, device_id="phone", ip_address="1.1.1.1")
        for i in range(30)
    ]
    bare = card_only_scores(events)
    proc = StreamProcessor()
    decisions = proc.process_many(events)
    last = decisions[-1]
    assert last.probability > bare[-1]  # device layer helps
    assert "device_spend_1h" in last.contributions
    assert last.probability < proc.alert_threshold  # ...but the gap is real


def test_slow_drip_rotation_stays_sub_alert_known_gap():
    """Slow drip: one card, a fresh device+IP every ~10 minutes, $900.

    Each event fires the context-change signals, but no burst ever
    forms and the drip never accelerates. Scores plateau well under
    the alert line; catching this pattern requires longitudinal case
    review, and the suite says so instead of tuning thresholds until
    ordinary travellers alert too.
    """
    events = [
        ev(amount=900.0, t=i * 600.0, device_id=f"device-{i}",
           ip_address=f"198.51.100.{i}", location_country="US")
        for i in range(12)
    ]
    proc = StreamProcessor()
    decisions = proc.process_many(events)
    assert max(d.probability for d in decisions) < proc.alert_threshold
    assert max(d.probability for d in decisions) > 0.25  # visible, not alerting


def test_shared_household_device_does_not_false_positive():
    """Three family cards on one tablet, ordinary spend, spread out.

    The countermeasure must not punish the legitimate version of
    'many cards, one device': fan-out within any single hour stays at
    two cards and volume is unremarkable, so no device signal fires.
    """
    events = []
    t = 0.0
    for card in ("card-a", "card-b", "card-c"):
        for _ in range(2):
            events.append(
                ev(card=card, amount=42.0, t=t, device_id="family-ipad",
                   ip_address="192.0.2.10")
            )
            t += 5400.0  # 90 minutes apart
    proc = StreamProcessor()
    decisions = proc.process_many(events)
    assert not any(d.is_alert for d in decisions)
    for d in decisions:
        assert not any(k.startswith("device_") for k in d.contributions)
