"""Score explanation engine for the streaming rules layer.

A fraud score that cannot explain itself is an operational liability:
analysts cannot disposition alerts, and "the model said so" is not an
audit trail. :func:`explain_score` decomposes a velocity risk score
into its contributing signals with **signed contributions in score
space** that sum back to the score itself:

- Every signal in :func:`app.streaming.velocity.velocity_risk_score`
  carries a raw weight (positive for risk signals, negative for the
  protective signals). The score is the saturating squash
  ``raw / (1 + raw)`` of the summed raw weight.
- Each signal's score-space contribution is its proportional share of
  the score: ``score * raw_i / raw_total``. Shares keep the raw signs,
  so reassurance visibly offsets risk, and the shares sum to the
  (unrounded) score by construction — a property the tests assert on
  every scenario rather than spot-check.

Drift context is annotation, not score mass: when the caller supplies
a :class:`~app.monitoring.drift.DriftReport` showing the amount
distribution has drifted, amount-signal explanations say so. Drift
never invents contribution weight; the sum-check is unaffected.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.streaming.velocity import VelocityFeatures, velocity_risk_score

#: signal name -> (category, analyst-facing label)
SIGNAL_INFO: Dict[str, tuple] = {
    "burst_1m": ("velocity", "Burst in the last minute"),
    "burst_10m": ("velocity", "Burst in the last 10 minutes"),
    "burst_1h": ("velocity", "Elevated hourly volume"),
    "spend_1h": ("amount", "Hourly spend"),
    "amount_spike": ("amount", "Amount far above the card's norm"),
    "device_changed": ("device", "Device changed"),
    "new_device": ("device", "First-seen device"),
    "device_hopping": ("device", "Many devices in 24 h"),
    "ip_changed": ("context", "IP address changed"),
    "country_changed": ("context", "Country changed"),
    "country_hopping": ("context", "Many countries in 24 h"),
    "known_device": ("device", "Established device"),
    "typical_amount": ("amount", "Typical amount for this card"),
    "steady_context": ("context", "Steady country and network"),
    "device_card_spray": ("device", "One device spraying many cards"),
    "device_burst": ("velocity", "Device-wide burst across cards"),
    "device_spend_1h": ("amount", "Device-wide hourly spend"),
}


def _detail(name: str, f: VelocityFeatures) -> str:
    """One factual sentence per signal, built from the feature values."""
    if name == "burst_1m":
        return f"{f.txn_count_1m} transactions in the last minute"
    if name == "burst_10m":
        return f"{f.txn_count_10m} transactions in the last 10 minutes"
    if name == "burst_1h":
        return f"{f.txn_count_1h} transactions in the last hour"
    if name == "spend_1h":
        return f"${f.amount_sum_1h:,.2f} spent in the last hour"
    if name == "amount_spike":
        return (
            f"amount is {f.amount_ratio_to_mean_24h:.1f}x the card's "
            "24 h average amount"
        )
    if name == "device_changed":
        return "device differs from the card's previous transaction"
    if name == "new_device":
        return "first transaction from this device in 24 h"
    if name == "device_hopping":
        return f"{f.unique_devices_24h} distinct devices in 24 h"
    if name == "ip_changed":
        return "IP address differs from the previous transaction"
    if name == "country_changed":
        return "country differs from the previous transaction"
    if name == "country_hopping":
        return f"{f.unique_countries_24h} distinct countries in 24 h"
    if name == "known_device":
        return "the card's one established device, unchanged all day"
    if name == "typical_amount":
        return "amount is in line with the card's usual spend"
    if name == "steady_context":
        return "same country and network context all day"
    if name == "device_card_spray":
        return "a single device is transacting across many cards within the hour"
    if name == "device_burst":
        return "the device's aggregate transaction rate is at burst level"
    if name == "device_spend_1h":
        return "spend across all cards on this device is at bust-out level"
    return name


@dataclass
class SignalExplanation:
    name: str
    category: str
    label: str
    direction: str  # "increases_risk" | "reduces_risk"
    raw_contribution: float
    score_contribution: float  # signed; shares sum to the score
    detail: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "category": self.category,
            "label": self.label,
            "direction": self.direction,
            "raw_contribution": self.raw_contribution,
            "score_contribution": round(self.score_contribution, 6),
            "detail": self.detail,
        }


@dataclass
class ScoreExplanation:
    """A score, decomposed. ``signals`` is sorted by |contribution|."""

    score: float
    raw_score: float
    signals: List[SignalExplanation] = field(default_factory=list)
    drift_notes: List[str] = field(default_factory=list)
    summary: str = ""

    def top(self, n: int = 3) -> List[SignalExplanation]:
        return self.signals[:n]

    @property
    def protective(self) -> List[SignalExplanation]:
        return [s for s in self.signals if s.direction == "reduces_risk"]

    def to_dict(self) -> Dict[str, object]:
        return {
            "score": self.score,
            "raw_score": round(self.raw_score, 6),
            "signals": [s.to_dict() for s in self.signals],
            "drift_notes": list(self.drift_notes),
            "summary": self.summary,
        }


def explain_score(
    features: VelocityFeatures,
    drift_report: Optional[object] = None,
    extra_contributions: Optional[Dict[str, float]] = None,
    protective_suspended: bool = False,
) -> ScoreExplanation:
    """Decompose the velocity risk score for ``features``.

    ``drift_report`` is an optional DriftReport (or any object with a
    ``features`` list of per-feature drift entries); it annotates —
    never reweights — the explanation. ``extra_contributions`` merges
    additional signed raw contributions into the same ledger (the
    device-graph layer's signals), so a combined score still
    decomposes exactly. ``protective_suspended`` drops the card-level
    protective (negative) contributions before merging: when the
    device layer fires, the premise of the reassurance signals — that
    the surrounding context looks normal — has already failed, so the
    processor voids them for that decision and the explanation must
    mirror the decision it explains.
    """
    score, contributions = velocity_risk_score(features)
    if extra_contributions:
        if protective_suspended:
            contributions = {
                k: v for k, v in contributions.items() if v >= 0
            }
        contributions = {**contributions, **extra_contributions}
        raw_merged = max(0.0, sum(contributions.values()))
        score = round(raw_merged / (1.0 + raw_merged), 4) if raw_merged > 0 else 0.0
    raw_total = max(0.0, sum(contributions.values()))
    unrounded = raw_total / (1.0 + raw_total) if raw_total > 0 else 0.0

    drift_notes = _drift_notes(drift_report)
    amount_drifted = any("amount" in note for note in drift_notes)

    signals: List[SignalExplanation] = []
    for name, raw_c in contributions.items():
        share = unrounded * (raw_c / raw_total) if raw_total > 0 else 0.0
        category, label = SIGNAL_INFO.get(name, ("other", name))
        detail = _detail(name, features)
        if amount_drifted and category == "amount" and raw_c > 0:
            detail += (
                "; note: the amount distribution is currently drifting "
                "versus its reference window, so amount signals deserve "
                "extra scrutiny"
            )
        signals.append(
            SignalExplanation(
                name=name,
                category=category,
                label=label,
                direction="increases_risk" if raw_c > 0 else "reduces_risk",
                raw_contribution=raw_c,
                score_contribution=share,
                detail=detail,
            )
        )
    signals.sort(key=lambda s: abs(s.score_contribution), reverse=True)

    return ScoreExplanation(
        score=score,
        raw_score=raw_total,
        signals=signals,
        drift_notes=drift_notes,
        summary=_summarise(score, signals),
    )


def _drift_notes(drift_report: Optional[object]) -> List[str]:
    if drift_report is None:
        return []
    notes: List[str] = []
    for fd in getattr(drift_report, "features", []) or []:
        status = getattr(fd, "status", "ok")
        if status in ("warn", "alert"):
            notes.append(
                f"{getattr(fd, 'feature', '?')} distribution drift: "
                f"PSI {getattr(fd, 'psi', 0.0):.3f} ({status})"
            )
    return notes


def _summarise(score: float, signals: List[SignalExplanation]) -> str:
    if not signals or score == 0.0:
        return "No risk signals fired; the transaction matches the card's normal pattern."
    drivers = [s for s in signals if s.score_contribution > 0][:3]
    offsets = [s for s in signals if s.score_contribution < 0][:2]
    parts = [
        "Score "
        + f"{score:.2f} driven by "
        + ", ".join(
            f"{s.label.lower()} ({s.score_contribution:+.2f})" for s in drivers
        )
    ]
    if offsets:
        parts.append(
            "offset by "
            + ", ".join(
                f"{s.label.lower()} ({s.score_contribution:+.2f})" for s in offsets
            )
        )
    return "; ".join(parts) + "."
