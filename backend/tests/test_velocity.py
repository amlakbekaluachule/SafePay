"""Tests for streaming velocity features on synthetic event streams."""
from app.streaming.events import TransactionEvent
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


def test_first_event_has_unit_counts():
    tracker = VelocityTracker()
    f = tracker.observe(ev(t=0))
    assert f.txn_count_1m == 1
    assert f.txn_count_24h == 1
    assert f.amount_sum_24h == 50.0
    assert f.seconds_since_last_txn == -1.0
    assert f.device_changed is False


def test_burst_counts_across_windows():
    tracker = VelocityTracker()
    # 12 events inside one minute, then one an hour later.
    last = None
    for i in range(12):
        last = tracker.observe(ev(t=i * 4.0))
    assert last.txn_count_1m == 12
    assert last.txn_count_10m == 12
    later = tracker.observe(ev(t=3600.0))
    assert later.txn_count_1m == 1
    assert later.txn_count_10m == 1
    # The burst (t=4..44) is still inside the trailing hour; only t=0 aged out.
    assert later.txn_count_1h == 12
    assert later.txn_count_24h == 13


def test_window_boundary_event_ages_out_at_exactly_span():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0))
    f = tracker.observe(ev(t=60.0))
    # Half-open window (now-60, now]: the t=0 event has just aged out.
    assert f.txn_count_1m == 1
    f = tracker.observe(ev(t=119.0))
    assert f.txn_count_1m == 2  # t=60 and t=119 are both inside (59, 119]


def test_amount_sums_and_max():
    tracker = VelocityTracker()
    tracker.observe(ev(amount=10.0, t=0))
    tracker.observe(ev(amount=999.0, t=10))
    f = tracker.observe(ev(amount=20.0, t=20))
    assert f.amount_sum_1m == 1029.0
    assert f.amount_max_24h == 999.0
    assert f.amount_ratio_to_mean_24h < 1.0  # 20 is below the 3-event mean


def test_device_and_ip_change_signals():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0, device_id="phone", ip_address="1.1.1.1"))
    same = tracker.observe(ev(t=30, device_id="phone", ip_address="1.1.1.1"))
    assert same.device_changed is False and same.is_new_device is False
    changed = tracker.observe(ev(t=60, device_id="laptop", ip_address="2.2.2.2"))
    assert changed.device_changed is True
    assert changed.ip_changed is True
    assert changed.is_new_device is True
    assert changed.is_new_ip is True
    assert changed.unique_devices_24h == 2
    assert changed.unique_ips_24h == 2


def test_country_change_and_hopping():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0, location_country="US"))
    f = tracker.observe(ev(t=100, location_country="GB"))
    assert f.country_changed is True
    f = tracker.observe(ev(t=200, location_country="FR"))
    assert f.unique_countries_24h == 3


def test_state_evicted_after_24h():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0))
    tracker.observe(ev(t=100))
    f = tracker.observe(ev(t=90000.0))  # 25h later: earlier events evicted
    assert f.txn_count_24h == 1
    assert tracker.card_count() == 1


def test_cards_are_isolated():
    tracker = VelocityTracker()
    tracker.observe(ev(card="a", t=0))
    tracker.observe(ev(card="a", t=1))
    f = tracker.observe(ev(card="b", t=2))
    assert f.txn_count_24h == 1
    assert tracker.card_count() == 2


def test_out_of_order_events_are_ordered_by_event_time():
    tracker = VelocityTracker()
    tracker.observe(ev(t=100))
    f = tracker.observe(ev(t=50))  # arrives late, belongs earlier
    assert f.txn_count_1m == 1  # at t=50 the t=100 event is in its future
    assert f.seconds_since_last_txn == -1.0
    g = tracker.observe(ev(t=120))
    assert g.txn_count_1m == 2  # t=100 and t=120
    assert g.seconds_since_last_txn == 20.0


def test_new_device_judged_against_prior_events_only():
    tracker = VelocityTracker()
    tracker.observe(ev(t=100, device_id="laptop", ip_address="1.1.1.1"))
    tracker.observe(ev(t=150, device_id="tablet", ip_address="2.2.2.2"))
    # Arrives out of order: at t=120 the tablet / 2.2.2.2 had never been
    # seen *yet* in event time, even though a later event already used
    # them. The old whole-day scan judged it against its own future and
    # reported not-new.
    f = tracker.observe(ev(t=120, device_id="tablet", ip_address="2.2.2.2"))
    assert f.is_new_device is True
    assert f.is_new_ip is True
    # In-order arrival of the same context is, of course, not new.
    g = tracker.observe(ev(t=200, device_id="tablet", ip_address="2.2.2.2"))
    assert g.is_new_device is False
    assert g.is_new_ip is False


def test_peek_does_not_mutate_state():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0))
    peeked = tracker.peek(ev(t=10))
    assert peeked.txn_count_24h == 2
    real = tracker.observe(ev(t=20))
    assert real.txn_count_24h == 2  # peeked event was not recorded


def test_card_testing_burst_scores_high():
    tracker = VelocityTracker()
    score = 0.0
    for i in range(15):
        f = tracker.observe(ev(amount=1.0, t=i * 3.0))
        score, contrib = velocity_risk_score(f)
    assert score > 0.4
    assert contrib.get("burst_1m", 0) > 0


def test_quiet_card_scores_near_zero():
    tracker = VelocityTracker()
    f = tracker.observe(ev(amount=42.0, t=0, device_id="phone"))
    score, contrib = velocity_risk_score(f)
    assert score == 0.0
    assert contrib == {}


def test_takeover_pattern_accumulates_signals():
    tracker = VelocityTracker()
    tracker.observe(ev(t=0, device_id="phone", ip_address="1.1.1.1", location_country="US"))
    f = tracker.observe(
        ev(amount=2500.0, t=120, device_id="unknown-pc", ip_address="9.9.9.9",
           location_country="RU")
    )
    score, contrib = velocity_risk_score(f)
    assert contrib["device_changed"] > 0
    assert contrib["country_changed"] > 0
    assert score > 0.3


def test_protective_signals_reward_established_normal_behaviour():
    tracker = VelocityTracker()
    score, contrib = 1.0, {}
    for i in range(8):
        f = tracker.observe(
            ev(amount=50.0, t=i * 600.0, device_id="phone", ip_address="1.1.1.1")
        )
        score, contrib = velocity_risk_score(f)
    # Same device all day, one country, typical amounts: all three
    # protective signals fire as negative (signed) contributions and
    # the score is floored at exactly zero.
    assert contrib["known_device"] == -0.06
    assert contrib["typical_amount"] == -0.05
    assert contrib["steady_context"] == -0.04
    assert score == 0.0


def test_protective_signals_need_an_established_history():
    tracker = VelocityTracker()
    # Two normal events are not yet a track record: no reassurance.
    for i in range(2):
        f = tracker.observe(
            ev(amount=50.0, t=i * 600.0, device_id="phone", ip_address="1.1.1.1")
        )
    _, contrib = velocity_risk_score(f)
    assert "known_device" not in contrib
    assert "typical_amount" not in contrib
    assert "steady_context" not in contrib


def test_protective_signals_offset_mild_risk():
    tracker = VelocityTracker()
    for i in range(6):
        tracker.observe(
            ev(amount=50.0, t=i * 600.0, device_id="phone", ip_address="1.1.1.1")
        )
    # A mild burst on an otherwise established card: gross burst weight
    # 0.09 * (5 - 3) = 0.18, protective weight -0.15, net raw 0.03.
    last = None
    for i in range(5):
        last = tracker.observe(
            ev(amount=50.0, t=3600.0 + i * 5.0, device_id="phone",
               ip_address="1.1.1.1")
        )
    score, contrib = velocity_risk_score(last)
    assert contrib["burst_1m"] > 0
    assert contrib["known_device"] < 0
    assert score == round(0.03 / 1.03, 4)


def test_event_validation_rejects_bad_amounts():
    import pytest

    with pytest.raises(ValueError):
        ev(amount=-5.0)
    with pytest.raises(ValueError):
        ev(amount=float("nan"))


def test_event_round_trip_through_dict():
    e = ev(t=5, device_id="d1")
    clone = TransactionEvent.from_dict(e.to_dict())
    assert clone == e
