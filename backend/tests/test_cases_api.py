"""End-to-end tests for the case management API and rule sandbox."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.prediction import Prediction
from app.models.transaction import Transaction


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


def seed_transaction(session_factory, probability=0.93, suffix="1"):
    db = session_factory()
    txn = Transaction(
        id=f"txn-{suffix}", user_id="user-1", card_id="card-1", amount=4500.0,
        currency="USD", merchant_id="m-1", merchant_category="electronics",
        transaction_type="purchase", location_country="US",
    )
    pred = Prediction(
        id=f"pred-{suffix}", transaction_id=txn.id,
        fraud_probability=probability, is_fraud=probability >= 0.5,
        threshold=0.5, model_version="ulb-xgb-1.0", inference_time_ms=3.2,
    )
    db.add(txn)
    db.add(pred)
    db.commit()
    txn_id = txn.id
    db.close()
    return txn_id


def test_full_case_workflow(client, session_factory):
    txn_id = seed_transaction(session_factory)
    # Open the case
    r = client.post("/api/v1/cases/", json={"transaction_id": txn_id})
    assert r.status_code == 200
    case = r.json()
    assert case["status"] == "open"
    assert case["priority"] == "critical"  # 0.93 probability
    case_id = case["id"]

    # Idempotent: opening again returns the same case
    again = client.post("/api/v1/cases/", json={"transaction_id": txn_id}).json()
    assert again["id"] == case_id

    # Assign
    r = client.post(f"/api/v1/cases/{case_id}/assign", json={"analyst": "bekalu"})
    assert r.json()["status"] == "in_review"
    assert r.json()["assigned_to"] == "bekalu"

    # Queue filters see it
    queue = client.get("/api/v1/cases/", params={"assigned_to": "bekalu"}).json()
    assert [c["id"] for c in queue] == [case_id]
    summary = client.get("/api/v1/cases/summary").json()
    assert summary["open_total"] == 1

    # Decide: block it
    r = client.post(
        f"/api/v1/cases/{case_id}/decide",
        json={"decision": "block", "analyst": "bekalu", "note": "confirmed fraud ring"},
    )
    assert r.json()["status"] == "blocked"
    assert r.json()["decided_at"] is not None

    # Audit log tells the whole story, in order
    detail = client.get(f"/api/v1/cases/{case_id}").json()
    actions = [a["action"] for a in detail["audit_log"]]
    assert actions == ["created", "assigned", "block"]
    assert detail["audit_log"][-1]["note"] == "confirmed fraud ring"

    # Closed cases leave the open queue
    assert client.get("/api/v1/cases/", params={"open_only": True}).json() == []


def test_escalate_requeues_at_critical(client, session_factory):
    txn_id = seed_transaction(session_factory, probability=0.6, suffix="2")
    case_id = client.post("/api/v1/cases/", json={"transaction_id": txn_id}).json()["id"]
    r = client.post(
        f"/api/v1/cases/{case_id}/decide",
        json={"decision": "escalate", "analyst": "junior", "note": "needs senior review"},
    )
    body = r.json()
    assert body["status"] == "escalated"
    assert body["priority"] == "critical"
    assert body["assigned_to"] is None
    assert body["decided_at"] is None


def test_unknown_transaction_and_case_404(client):
    assert client.post("/api/v1/cases/", json={"transaction_id": "nope"}).status_code == 404
    assert client.get("/api/v1/cases/nope").status_code == 404


def test_invalid_decision_is_422(client, session_factory):
    txn_id = seed_transaction(session_factory, suffix="3")
    case_id = client.post("/api/v1/cases/", json={"transaction_id": txn_id}).json()["id"]
    r = client.post(
        f"/api/v1/cases/{case_id}/decide",
        json={"decision": "shrug", "analyst": "x"},
    )
    assert r.status_code == 422


def _records():
    """Labelled history: bursts are fraud, quiet cards are legitimate."""
    records = []
    for i in range(10):  # fraud: heavy bursts
        records.append({
            "id": f"fraud-{i}",
            "label": 1,
            "features": {"txn_count_1m": 12.0, "txn_count_10m": 30.0,
                         "amount_sum_1h": 800.0, "device_changed": 1.0,
                         "ip_changed": 0.0, "country_changed": 0.0,
                         "unique_countries_24h": 1.0, "unique_devices_24h": 1.0,
                         "amount_ratio_to_mean_24h": 1.5},
        })
    for i in range(10):  # legitimate: quiet
        records.append({
            "id": f"legit-{i}",
            "label": 0,
            "features": {"txn_count_1m": 1.0, "txn_count_10m": 2.0,
                         "amount_sum_1h": 60.0, "device_changed": 0.0,
                         "ip_changed": 0.0, "country_changed": 0.0,
                         "unique_countries_24h": 1.0, "unique_devices_24h": 1.0,
                         "amount_ratio_to_mean_24h": 1.0},
        })
    return records


def test_sandbox_replay_reports_deltas(client):
    candidate = {
        "name": "burst-only",
        "alert_threshold": 0.3,
        "rules": [
            {"name": "burst", "feature": "txn_count_1m", "op": ">",
             "threshold": 6.0, "weight": 0.5},
        ],
    }
    r = client.post(
        "/api/v1/cases/sandbox/replay",
        json={"records": _records(), "candidate": candidate},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["baseline"]["recall"] == 1.0   # default rules catch all bursts
    assert data["candidate"]["recall"] == 1.0
    assert data["candidate"]["precision"] == 1.0


def test_sandbox_weaker_candidate_shows_recall_loss(client):
    baseline = {
        "name": "base", "alert_threshold": 0.5,
        "rules": [{"name": "burst", "feature": "txn_count_1m", "op": ">",
                   "threshold": 6.0, "weight": 1.2}],
    }
    candidate = {
        "name": "weak", "alert_threshold": 0.5,
        "rules": [{"name": "burst", "feature": "txn_count_1m", "op": ">",
                   "threshold": 50.0, "weight": 1.2}],  # never fires
    }
    r = client.post(
        "/api/v1/cases/sandbox/replay",
        json={"records": _records(), "candidate": candidate, "baseline": baseline},
    )
    data = r.json()
    assert data["delta"]["recall"] == -1.0
    assert data["lost_catches"] == 10
    assert data["new_catches"] == 0
