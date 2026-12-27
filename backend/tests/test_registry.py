"""Tests for the model registry lifecycle."""
import pytest

from app.governance.metrics import ModelMetrics
from app.governance.registry import ModelRegistry


def metrics(pr_auc=0.70, recall=0.75, precision=0.79):
    return ModelMetrics(
        pr_auc=pr_auc, roc_auc=0.97, precision=precision, recall=recall,
        f1=0.77, threshold=0.8, tp=74, fp=20, tn=56844, fn=24,
        n_samples=56962, n_positive=98,
    )


def test_register_and_get(tmp_path):
    reg = ModelRegistry(tmp_path)
    rec = reg.register("v1", "models/v1.pkl", metrics(), dataset="ulb-test")
    assert rec.status == "candidate"
    assert reg.get("v1").metrics["pr_auc"] == 0.70


def test_duplicate_version_rejected(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl")
    with pytest.raises(ValueError):
        reg.register("v1", "b.pkl")


def test_unknown_version_raises(tmp_path):
    reg = ModelRegistry(tmp_path)
    with pytest.raises(KeyError):
        reg.get("nope")


def test_promotion_retires_previous_champion(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl")
    reg.promote("v1")
    reg.register("v2", "b.pkl")
    reg.promote("v2")
    assert reg.champion().version == "v2"
    assert reg.get("v1").status == "retired"
    champs = reg.list_versions(status="champion")
    assert len(champs) == 1


def test_registry_persists_across_instances(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl", metrics(), dataset="ulb-test")
    reg.promote("v1")
    reopened = ModelRegistry(tmp_path)
    assert reopened.champion().version == "v1"
    assert reopened.get("v1").metrics["recall"] == 0.75
    history_events = [h["event"] for h in reopened.get("v1").history]
    assert "registered" in history_events and "champion" in history_events


def test_challenger_tracking(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl")
    reg.register("v2", "b.pkl")
    assert reg.challenger() is None
    reg.mark_challenger("v2")
    assert reg.challenger().version == "v2"


def test_attach_metrics_replaces(tmp_path):
    reg = ModelRegistry(tmp_path)
    reg.register("v1", "a.pkl")
    reg.attach_metrics("v1", metrics(pr_auc=0.55))
    assert reg.get("v1").metrics["pr_auc"] == 0.55
