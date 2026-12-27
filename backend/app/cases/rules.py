"""Declarative fraud rules for the tuning sandbox.

The live velocity scorer (:func:`app.streaming.velocity.velocity_risk_score`)
has its weights compiled in. Analysts cannot retune compiled code safely,
so the sandbox works with *declarative* rules instead: each rule watches
one feature, fires when a comparison holds, and contributes a weight.
A rule set's raw score is the sum of fired weights, squashed to [0, 1)
exactly like the live scorer, so sandbox numbers are comparable with
live behaviour.

The default rule set mirrors the live velocity scorer's signals, which is
what makes the sandbox useful: start from production behaviour, change
one weight or threshold, and replay history to see the precision/recall
delta *before* anything is activated.
"""
from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping

_OPS: Dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
}


@dataclass(frozen=True)
class Rule:
    """One declarative rule: when ``feature <op> threshold``, add ``weight``."""

    name: str
    feature: str
    op: str
    threshold: float
    weight: float

    def __post_init__(self) -> None:
        if self.op not in _OPS:
            raise ValueError(f"unsupported rule operator {self.op!r}")
        if self.weight < 0:
            raise ValueError("rule weight must be non-negative")

    def fires(self, features: Mapping[str, float]) -> bool:
        value = features.get(self.feature)
        if value is None:
            return False  # missing feature: rule cannot fire (fail closed)
        return _OPS[self.op](float(value), self.threshold)

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "feature": self.feature,
            "op": self.op,
            "threshold": self.threshold,
            "weight": self.weight,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "Rule":
        return cls(
            name=str(data["name"]),
            feature=str(data["feature"]),
            op=str(data["op"]),
            threshold=float(data["threshold"]),  # type: ignore[arg-type]
            weight=float(data["weight"]),  # type: ignore[arg-type]
        )


@dataclass
class RuleSet:
    """A named bundle of rules plus the alert threshold applied to its score."""

    name: str
    rules: List[Rule] = field(default_factory=list)
    alert_threshold: float = 0.5

    def score(self, features: Mapping[str, float]) -> "tuple[float, Dict[str, float]]":
        """Score a feature dict; returns (probability, per-rule contributions)."""
        contributions: Dict[str, float] = {}
        raw = 0.0
        for rule in self.rules:
            if rule.fires(features):
                contributions[rule.name] = rule.weight
                raw += rule.weight
        return raw / (1.0 + raw), contributions  # same saturating squash as live

    def is_alert(self, features: Mapping[str, float]) -> bool:
        score, _ = self.score(features)
        return score >= self.alert_threshold

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "alert_threshold": self.alert_threshold,
            "rules": [r.to_dict() for r in self.rules],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> "RuleSet":
        return cls(
            name=str(data.get("name", "custom")),
            alert_threshold=float(data.get("alert_threshold", 0.5)),  # type: ignore[arg-type]
            rules=[Rule.from_dict(r) for r in data.get("rules", [])],  # type: ignore[union-attr]
        )


def default_ruleset() -> RuleSet:
    """Rule-set twin of the live velocity scorer's signal weights.

    Kept in step with ``velocity_risk_score`` by the sandbox tests: the
    same feature snapshots must alert under both, so a sandbox experiment
    starts from production behaviour rather than from a toy.
    """
    return RuleSet(
        name="velocity-default",
        alert_threshold=0.5,
        rules=[
            # Tiered burst rules approximate the live scorer's per-count
            # linear weights (0.09 per extra txn in 1m, 0.05 in 10m) with
            # steps, since a declarative rule fires at most once.
            Rule("burst_1m_t1", "txn_count_1m", ">", 6.0, 0.40),
            Rule("burst_1m_t2", "txn_count_1m", ">", 10.0, 0.50),
            Rule("burst_1m_t3", "txn_count_1m", ">", 20.0, 0.60),
            Rule("burst_10m_t1", "txn_count_10m", ">", 12.0, 0.35),
            Rule("burst_10m_t2", "txn_count_10m", ">", 25.0, 0.50),
            Rule("spend_1h_high", "amount_sum_1h", ">=", 5000.0, 0.25),
            Rule("spend_1h_mid", "amount_sum_1h", ">=", 2000.0, 0.12),
            Rule("amount_spike", "amount_ratio_to_mean_24h", ">=", 5.0, 0.18),
            Rule("device_changed", "device_changed", "==", 1.0, 0.15),
            Rule("ip_changed", "ip_changed", "==", 1.0, 0.10),
            Rule("country_changed", "country_changed", "==", 1.0, 0.15),
            Rule("country_hopping", "unique_countries_24h", ">=", 3.0, 0.15),
            Rule("device_hopping", "unique_devices_24h", ">=", 4.0, 0.12),
        ],
    )
