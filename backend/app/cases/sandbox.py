"""Rule-tuning sandbox: replay history against modified rules before activation.

Changing a fraud rule in production to "see what happens" is how you
either miss a fraud ring or drown the analyst queue. The sandbox is the
safe alternative: take labelled historical transactions (features as
they were computed at scoring time, plus the eventual label), replay
them against a candidate rule set, and read off the precision/recall
delta against the current rules.

Nothing in this module touches live state: replays run against a fresh
:class:`~app.streaming.velocity.VelocityTracker` semantics by using the
stored feature snapshots, and results are pure values. Activation is a
separate, human decision taken with the delta report in hand.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Sequence

from app.cases.rules import RuleSet


@dataclass
class ReplayRecord:
    """One historical transaction: stored features + eventual label."""

    features: Dict[str, float]
    label: int  # 1 = confirmed fraud, 0 = legitimate
    record_id: str = ""


@dataclass
class SandboxResult:
    ruleset: str
    n: int
    alerts: int
    tp: int
    fp: int
    tn: int
    fn: int

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 0.0

    def to_dict(self) -> Dict[str, object]:
        return {
            "ruleset": self.ruleset,
            "n": self.n,
            "alerts": self.alerts,
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
        }


def replay(records: Sequence[ReplayRecord], ruleset: RuleSet) -> SandboxResult:
    """Replay labelled history through ``ruleset`` and count the outcomes."""
    tp = fp = tn = fn = 0
    for record in records:
        alert = ruleset.is_alert(record.features)
        if alert and record.label == 1:
            tp += 1
        elif alert and record.label == 0:
            fp += 1
        elif not alert and record.label == 1:
            fn += 1
        else:
            tn += 1
    return SandboxResult(
        ruleset=ruleset.name, n=len(records), alerts=tp + fp,
        tp=tp, fp=fp, tn=tn, fn=fn,
    )


def compare_rulesets(
    records: Sequence[ReplayRecord],
    baseline: RuleSet,
    candidate: RuleSet,
) -> Dict[str, object]:
    """Replay both rule sets and report the candidate's deltas.

    The verdict fields answer the activation question directly: does the
    candidate catch fraud the baseline missed (``new_catches``), and what
    does it cost in extra false alerts (``new_false_alerts``)?
    """
    base = replay(records, baseline)
    cand = replay(records, candidate)

    base_alerts = {i for i, r in enumerate(records) if baseline.is_alert(r.features)}
    cand_alerts = {i for i, r in enumerate(records) if candidate.is_alert(r.features)}
    new_catches = sum(
        1 for i in cand_alerts - base_alerts if records[i].label == 1
    )
    new_false_alerts = sum(
        1 for i in cand_alerts - base_alerts if records[i].label == 0
    )
    lost_catches = sum(
        1 for i in base_alerts - cand_alerts if records[i].label == 1
    )
    return {
        "baseline": base.to_dict(),
        "candidate": cand.to_dict(),
        "delta": {
            "precision": round(cand.precision - base.precision, 4),
            "recall": round(cand.recall - base.recall, 4),
            "alerts": cand.alerts - base.alerts,
        },
        "new_catches": new_catches,
        "new_false_alerts": new_false_alerts,
        "lost_catches": lost_catches,
    }


def records_from_snapshots(
    snapshots: Sequence[Mapping[str, object]],
) -> List[ReplayRecord]:
    """Build replay records from API-style payloads.

    Each snapshot is ``{"features": {...}, "label": 0|1, "id": optional}``
    -- the shape an analyst exports from the case queue after outcomes are
    known.
    """
    records: List[ReplayRecord] = []
    for snap in snapshots:
        features = {k: float(v) for k, v in dict(snap["features"]).items()}  # type: ignore[arg-type]
        records.append(
            ReplayRecord(
                features=features,
                label=int(snap["label"]),  # type: ignore[arg-type]
                record_id=str(snap.get("id", "")),
            )
        )
    return records
