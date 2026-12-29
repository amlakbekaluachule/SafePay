"""Shadow-mode rule-set evaluation: candidate rules score live-shaped
traffic without being allowed to change a single decision.

The sandbox (:mod:`app.cases.sandbox`) answers "what *would have*
happened on labelled history?" Shadow mode answers the live version of
the same question: a candidate rule set runs alongside the active set
on the same feature snapshots, its scores and would-be alerts are
logged, and the *active* set's decision is the only one ever returned
to callers. Promotion stays a human decision taken with the comparison
report in hand -- this module has no activation path at all.

The comparison report answers the promotion-review questions:

- **Agreement rate** -- on what share of events do the two sets land on
  the same side of their alert thresholds?
- **Would-block deltas** -- events the shadow set would have alerted on
  that the active set cleared (candidate catches more), and the reverse
  (candidate would have *missed* alerts the active set raised).
- **Per-rule deltas** -- for every rule in either set, how often it
  fired under each set, so a reviewer can see *which* rule drives the
  disagreement instead of just *that* they disagree.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Sequence

from app.cases.rules import RuleSet


@dataclass
class ShadowRuleRecord:
    """One event scored by both sets; only the active decision is real."""

    active_score: float
    shadow_score: float
    active_alert: bool
    shadow_alert: bool
    active_fired: Dict[str, float]
    shadow_fired: Dict[str, float]

    @property
    def agrees(self) -> bool:
        return self.active_alert == self.shadow_alert

    @property
    def would_block(self) -> bool:
        """Shadow would have alerted where the active set cleared."""
        return self.shadow_alert and not self.active_alert

    @property
    def would_miss(self) -> bool:
        """Shadow would have cleared where the active set alerted."""
        return self.active_alert and not self.shadow_alert


@dataclass
class RuleDelta:
    """Fire-count comparison for one rule across the two sets."""

    name: str
    in_active: bool
    in_shadow: bool
    active_fires: int
    shadow_fires: int

    @property
    def delta(self) -> int:
        return self.shadow_fires - self.active_fires

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "in_active": self.in_active,
            "in_shadow": self.in_shadow,
            "active_fires": self.active_fires,
            "shadow_fires": self.shadow_fires,
            "delta": self.delta,
        }


@dataclass
class ShadowComparisonReport:
    n: int
    both_alert: int
    both_clear: int
    would_block: int
    would_miss: int
    mean_abs_score_gap: float
    rule_deltas: List[RuleDelta]

    @property
    def agreement_rate(self) -> float:
        return (self.both_alert + self.both_clear) / self.n if self.n else 0.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "n": self.n,
            "agreement_rate": round(self.agreement_rate, 4),
            "both_alert": self.both_alert,
            "both_clear": self.both_clear,
            "would_block": self.would_block,
            "would_miss": self.would_miss,
            "mean_abs_score_gap": round(self.mean_abs_score_gap, 4),
            "rule_deltas": [d.to_dict() for d in self.rule_deltas],
        }


@dataclass
class ShadowRuleEvaluator:
    """Scores feature snapshots with an active and a shadow rule set.

    :meth:`evaluate` returns the ACTIVE set's (score, contributions) --
    exactly what the caller would have gotten with no shadow attached.
    The shadow outcome is appended to the log and surfaces only through
    :meth:`comparison_report`.
    """

    active: RuleSet
    shadow: RuleSet
    records: List[ShadowRuleRecord] = field(default_factory=list)

    def evaluate(
        self, features: Mapping[str, float]
    ) -> "tuple[float, Dict[str, float]]":
        """Score one snapshot; returns the ACTIVE set's result only."""
        active_score, active_fired = self.active.score(features)
        shadow_score, shadow_fired = self.shadow.score(features)
        self.records.append(
            ShadowRuleRecord(
                active_score=active_score,
                shadow_score=shadow_score,
                active_alert=active_score >= self.active.alert_threshold,
                shadow_alert=shadow_score >= self.shadow.alert_threshold,
                active_fired=active_fired,
                shadow_fired=shadow_fired,
            )
        )
        return active_score, active_fired

    def evaluate_batch(
        self, snapshots: Sequence[Mapping[str, float]]
    ) -> "list[tuple[float, Dict[str, float]]]":
        """Score a batch; returns the active results, in order."""
        return [self.evaluate(s) for s in snapshots]

    def comparison_report(self) -> ShadowComparisonReport:
        """Agreement, would-block deltas and per-rule deltas so far."""
        records = self.records
        gaps = [abs(r.active_score - r.shadow_score) for r in records]

        active_names = {r.name for r in self.active.rules}
        shadow_names = {r.name for r in self.shadow.rules}
        deltas: List[RuleDelta] = []
        for name in sorted(active_names | shadow_names):
            deltas.append(
                RuleDelta(
                    name=name,
                    in_active=name in active_names,
                    in_shadow=name in shadow_names,
                    active_fires=sum(1 for r in records if name in r.active_fired),
                    shadow_fires=sum(1 for r in records if name in r.shadow_fired),
                )
            )
        # Rules that drive disagreement first: largest absolute delta,
        # then name for determinism.
        deltas.sort(key=lambda d: (-abs(d.delta), d.name))

        return ShadowComparisonReport(
            n=len(records),
            both_alert=sum(1 for r in records if r.active_alert and r.shadow_alert),
            both_clear=sum(1 for r in records if not r.active_alert and not r.shadow_alert),
            would_block=sum(1 for r in records if r.would_block),
            would_miss=sum(1 for r in records if r.would_miss),
            mean_abs_score_gap=sum(gaps) / len(gaps) if gaps else 0.0,
            rule_deltas=deltas,
        )
