"""Point-in-time feature store with freshness enforcement.

Streaming features are only meaningful with their *event time*: a
"transactions in the last hour" value computed at 10:00 must not leak
into a decision being reconstructed for 09:00, and a feature whose
upstream pipeline stalled an hour ago must not silently pose as live.
This module is the store that keeps both promises:

- :class:`PointInTimeFeatureStore` keeps every version of every
  feature, stamped with the event time it describes. ``snapshot_as_of``
  returns, per feature, the newest version whose event time is at or
  before the requested instant -- point-in-time correct by construction,
  so offline evaluation and incident reconstruction read exactly what
  the scorer could have seen at that moment.
- :class:`FreshnessMonitor` compares each feature's event time against
  a per-feature (or global) maximum age, evaluated against an
  injectable clock, and reports which features are stale and by how
  much.
- :class:`StoreScorer` is where enforcement lives. In ``degrade`` mode
  a stale feature is *dropped* before scoring -- the rule layer fails
  closed on missing features -- and the result carries an explicit
  ``degraded`` flag naming the dropped features. In ``refuse`` mode a
  stale feature raises :class:`StaleFeatureError` instead of producing
  a score built on expired data. What never happens is the third
  option most systems quietly choose: scoring on stale data with no
  signal that anything was wrong.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Mapping, Optional

from app.cases.rules import RuleSet

#: Default maximum age for a feature to count as fresh, in seconds.
DEFAULT_MAX_AGE_SECONDS = 300.0

MODE_DEGRADE = "degrade"
MODE_REFUSE = "refuse"


class StaleFeatureError(RuntimeError):
    """Raised in refuse mode when a score would rest on stale features."""

    def __init__(self, entity: str, stale: "List[StaleFeature]") -> None:
        self.entity = entity
        self.stale = stale
        names = ", ".join(f"{s.feature} (age {s.age_seconds:.0f}s)" for s in stale)
        super().__init__(f"stale features for {entity}: {names}")


@dataclass(frozen=True)
class FeatureVersion:
    """One version of one feature: a value and the time it describes."""

    value: float
    event_time: float


@dataclass
class StaleFeature:
    feature: str
    age_seconds: float
    max_age_seconds: float

    def to_dict(self) -> Dict[str, object]:
        return {
            "feature": self.feature,
            "age_seconds": round(self.age_seconds, 3),
            "max_age_seconds": self.max_age_seconds,
        }


@dataclass
class FreshnessReport:
    """Freshness verdict for one entity at one instant."""

    entity: str
    at_time: float
    stale: List[StaleFeature] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)

    @property
    def is_fresh(self) -> bool:
        return not self.stale

    def to_dict(self) -> Dict[str, object]:
        return {
            "entity": self.entity,
            "at_time": self.at_time,
            "is_fresh": self.is_fresh,
            "stale": [s.to_dict() for s in self.stale],
            "missing": self.missing,
        }


class PointInTimeFeatureStore:
    """Versioned feature values keyed by (entity, feature, event time)."""

    def __init__(self) -> None:
        self._versions: Dict[str, Dict[str, List[FeatureVersion]]] = {}

    def put(
        self, entity: str, feature: str, value: float, event_time: float
    ) -> None:
        """Record that ``feature`` for ``entity`` was ``value`` at ``event_time``."""
        versions = self._versions.setdefault(entity, {}).setdefault(feature, [])
        versions.append(FeatureVersion(value=float(value), event_time=float(event_time)))
        versions.sort(key=lambda v: v.event_time)

    def get_as_of(
        self, entity: str, feature: str, at_time: float
    ) -> Optional[FeatureVersion]:
        """The newest version with event_time <= ``at_time`` (or None)."""
        versions = self._versions.get(entity, {}).get(feature, [])
        chosen: Optional[FeatureVersion] = None
        for version in versions:
            if version.event_time <= at_time:
                chosen = version
            else:
                break
        return chosen

    def snapshot_as_of(
        self, entity: str, at_time: float
    ) -> Dict[str, FeatureVersion]:
        """All features for ``entity`` as they stood at ``at_time``."""
        snapshot: Dict[str, FeatureVersion] = {}
        for feature in self._versions.get(entity, {}):
            version = self.get_as_of(entity, feature, at_time)
            if version is not None:
                snapshot[feature] = version
        return snapshot

    def features_for(self, entity: str) -> List[str]:
        return sorted(self._versions.get(entity, {}).keys())


class FreshnessMonitor:
    """Flags features whose event time is too old for the clock.

    ``max_age`` is a global default; ``per_feature`` overrides it for
    features with genuinely different cadences (a 24 h aggregate is
    allowed to be older than a 1-minute count). A feature with no
    version at or before ``at_time`` is reported as *missing*, which is
    a different failure from stale and is listed separately.
    """

    def __init__(
        self,
        max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS,
        per_feature: Optional[Mapping[str, float]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.max_age_seconds = float(max_age_seconds)
        self.per_feature = dict(per_feature or {})
        self.clock = clock

    def max_age_for(self, feature: str) -> float:
        return float(self.per_feature.get(feature, self.max_age_seconds))

    def check(
        self,
        store: PointInTimeFeatureStore,
        entity: str,
        features: Optional[List[str]] = None,
        at_time: Optional[float] = None,
    ) -> FreshnessReport:
        """Judge the freshness of ``entity``'s features at ``at_time``.

        ``at_time`` defaults to the monitor's clock -- pass a synthetic
        clock (or an explicit instant) to test time-dependent behaviour
        deterministically.
        """
        now = float(at_time) if at_time is not None else float(self.clock())
        names = features if features is not None else store.features_for(entity)
        snapshot = store.snapshot_as_of(entity, now)
        report = FreshnessReport(entity=entity, at_time=now)
        for feature in names:
            version = snapshot.get(feature)
            if version is None:
                report.missing.append(feature)
                continue
            age = now - version.event_time
            limit = self.max_age_for(feature)
            if age > limit:
                report.stale.append(
                    StaleFeature(feature=feature, age_seconds=age, max_age_seconds=limit)
                )
        return report


@dataclass
class GuardedScore:
    """A rule-set score plus the freshness verdict it was computed under."""

    score: float
    contributions: Dict[str, float]
    freshness: FreshnessReport
    degraded: bool
    dropped_features: List[str]

    def to_dict(self) -> Dict[str, object]:
        return {
            "score": round(self.score, 4),
            "contributions": self.contributions,
            "degraded": self.degraded,
            "dropped_features": self.dropped_features,
            "freshness": self.freshness.to_dict(),
        }


class StoreScorer:
    """Scores entities from the store, enforcing the freshness policy.

    - ``degrade`` (default): stale features are removed from the
      snapshot before scoring, so rules watching them fail closed, and
      the result's ``degraded`` flag names exactly what was dropped.
    - ``refuse``: any stale feature raises :class:`StaleFeatureError`;
      no score is produced on expired data.

    Missing features are not an error in either mode: the rule layer
    already fails closed on absent features, and the freshness report
    lists them under ``missing`` for diagnosis.
    """

    def __init__(
        self,
        store: PointInTimeFeatureStore,
        ruleset: RuleSet,
        monitor: Optional[FreshnessMonitor] = None,
        mode: str = MODE_DEGRADE,
    ) -> None:
        if mode not in (MODE_DEGRADE, MODE_REFUSE):
            raise ValueError(f"unknown freshness mode {mode!r}")
        self.store = store
        self.ruleset = ruleset
        self.monitor = monitor or FreshnessMonitor()
        self.mode = mode

    def score(self, entity: str, at_time: Optional[float] = None) -> GuardedScore:
        now = float(at_time) if at_time is not None else float(self.monitor.clock())
        report = self.monitor.check(self.store, entity, at_time=now)
        if report.stale and self.mode == MODE_REFUSE:
            raise StaleFeatureError(entity, report.stale)
        snapshot = self.store.snapshot_as_of(entity, now)
        features: Dict[str, float] = {
            name: version.value for name, version in snapshot.items()
        }
        dropped: List[str] = []
        if report.stale and self.mode == MODE_DEGRADE:
            dropped = [s.feature for s in report.stale]
            for name in dropped:
                features.pop(name, None)
        score, contributions = self.ruleset.score(features)
        return GuardedScore(
            score=score,
            contributions=contributions,
            freshness=report,
            degraded=bool(dropped),
            dropped_features=dropped,
        )
