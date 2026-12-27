"""End-to-end tests for the drift monitoring API."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app

rng = np.random.default_rng(7)


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_drift_endpoint_ok_for_stable_traffic(client):
    body = {
        "reference": {"amount": rng.normal(100, 30, 3000).tolist()},
        "current": {"amount": rng.normal(100, 30, 3000).tolist()},
    }
    r = client.post("/api/v1/monitoring/drift", json=body)
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_drift_endpoint_alerts_on_shift(client):
    body = {
        "reference": {"amount": rng.normal(100, 30, 3000).tolist()},
        "current": {"amount": rng.normal(220, 30, 3000).tolist()},
    }
    r = client.post("/api/v1/monitoring/drift", json=body)
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "alert"
    assert data["alert_features"] == ["amount"]


def test_drift_endpoint_missing_feature_is_422(client):
    body = {
        "reference": {"amount": [1.0, 2.0, 3.0]},
        "current": {"other": [1.0, 2.0, 3.0]},
    }
    r = client.post("/api/v1/monitoring/drift", json=body)
    assert r.status_code == 422


def test_thresholds_endpoint(client):
    r = client.get("/api/v1/monitoring/drift/thresholds")
    assert r.status_code == 200
    assert r.json()["psi_alert"] == 0.25
