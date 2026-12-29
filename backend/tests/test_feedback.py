"""Tests for the analyst feedback loop (app/governance/feedback.py).

Contract: decided cases become labelled data (blocked = fraud,
approved = legit; open/escalated cases never count), the sweep prices
each candidate threshold exactly, the recommendation is the measured
best-F1 threshold with the tradeoff in counts, and the report never
pretends anything was applied.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.governance.feedback import (
    LabeledExample,
    collect_labeled_cases,
    recalibration_report,
    threshold_sweep,
)
from app.main import app
from app.models.prediction import Prediction
from app.models.review_case import ReviewCase
from app.models.transaction import Transaction
from app.services.case_service import CaseService


def examples(*pairs):
    return [LabeledExample(score=s, label=y, case_id=str(i)) for i, (s, y) in enumerate(pairs)]


# A cleanly separable sample: fraud scored >= 0.6, legit <= 0.4, plus
# one hard case each way (fraud at 0.45, legit at 0.55).
SAMPLE = examples(
    (0.95, 1), (0.85, 1), (0.75, 1), (0.65, 1), (0.45, 1),
    (0.55, 0), (0.35, 0), (0.25, 0), (0.15, 0), (0.05, 0),
)


def test_sweep_counts_are_exact():
    rows = {r.threshold: r for r in threshold_sweep(SAMPLE, (0.5, 0.7))}
    at50 = rows[0.5]
    assert (at50.tp, at50.fp, at50.tn, at50.fn) == (4, 1, 4, 1)
    assert at50.precision == pytest.approx(0.8)
    assert at50.recall == pytest.approx(0.8)
    at70 = rows[0.7]
    assert (at70.tp, at70.fp, at70.tn, at70.fn) == (3, 0, 5, 2)
    assert at70.precision == 1.0


def test_recommendation_picks_measured_best_and_states_tradeoff():
    report = recalibration_report(SAMPLE, current_threshold=0.5)
    # At 0.4: tp=5, fp=1, fn=0 -> precision 0.833, recall 1.0, F1 ~0.909,
    # which beats 0.5 (F1 0.8), 0.6 (F1 ~0.889) and the rest of the grid.
    assert report["recommended_threshold"] == 0.4
    assert report["tradeoff_vs_current"]["extra_fraud_caught"] == 1
    assert report["tradeoff_vs_current"]["extra_false_alerts"] == 0
    assert report["current"]["threshold"] == 0.5
    assert report["n"] == 10
    assert report["n_confirmed_fraud"] == 5


def test_report_never_claims_to_apply_anything():
    report = recalibration_report(SAMPLE, current_threshold=0.5)
    assert report["applied"] is False
    assert "No threshold was changed" in report["note"]


def test_empty_feedback_is_an_error_not_a_fake_report():
    with pytest.raises(ValueError):
        recalibration_report([], current_threshold=0.5)


def test_single_class_sample_still_sweeps():
    rows = threshold_sweep(examples((0.9, 1), (0.8, 1)), (0.5,))
    assert rows[0].tp == 2 and rows[0].fn == 0
    assert rows[0].recall == 1.0


# -- DB collection + API ----------------------------------------------------

@pytest.fixture()
def session_factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


@pytest.fixture()
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _seed_case(session_factory, suffix, probability, decision=None):
    db = session_factory()
    txn = Transaction(
        id=f"txn-{suffix}", user_id="user-1", card_id="card-1", amount=100.0,
        currency="USD", merchant_id="m-1", merchant_category="retail",
        transaction_type="purchase", location_country="US",
    )
    pred = Prediction(
        id=f"pred-{suffix}", transaction_id=txn.id,
        fraud_probability=probability, is_fraud=probability >= 0.5,
        threshold=0.5, model_version="test", inference_time_ms=1.0,
    )
    db.add(txn)
    db.add(pred)
    db.commit()
    case = CaseService.create_case(db, txn, pred)
    if decision:
        case = CaseService.decide(db, case, decision, analyst="ana")
    case_id = case.id
    db.close()
    return case_id


def test_collect_only_counts_terminal_decisions(session_factory):
    _seed_case(session_factory, "f1", 0.9, decision="block")
    _seed_case(session_factory, "l1", 0.8, decision="approve")
    _seed_case(session_factory, "open", 0.7)                      # undecided
    _seed_case(session_factory, "esc", 0.6, decision="escalate")  # not an outcome
    db = session_factory()
    found = collect_labeled_cases(db)
    db.close()
    assert {(e.score, e.label) for e in found} == {(0.9, 1), (0.8, 0)}


def test_feedback_endpoint_reports_from_decided_cases(client, session_factory):
    _seed_case(session_factory, "f1", 0.9, decision="block")
    _seed_case(session_factory, "f2", 0.7, decision="block")
    _seed_case(session_factory, "l1", 0.2, decision="approve")
    r = client.get("/api/v1/cases/feedback/report", params={"current_threshold": 0.5})
    assert r.status_code == 200
    body = r.json()
    assert body["n"] == 3
    assert body["n_confirmed_fraud"] == 2
    assert body["applied"] is False
    assert body["current"]["tp"] == 2


def test_feedback_endpoint_409s_before_any_decisions(client):
    r = client.get("/api/v1/cases/feedback/report")
    assert r.status_code == 409
