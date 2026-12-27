"""Model registry: versioned model records with a promotion lifecycle.

The registry is a small JSON document on disk (one file per registry
directory) -- deliberately boring technology for an audit artifact. Every
version records who/what produced it, the artifact location, and the
metrics it earned at registration; lifecycle transitions are appended to
a history log inside the record so the file alone answers "when did this
model become champion, and what did it replace?".

Lifecycle::

    candidate -> challenger -> champion -> retired
                     \-> rejected (failed the promotion gate)

Only one champion exists at a time. Promoting a challenger retires the
previous champion in the same write, so the registry can never be left
with zero or two champions by a half-finished promotion.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from app.governance.metrics import ModelMetrics

STATUSES = ("candidate", "challenger", "champion", "rejected", "retired")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ModelVersion:
    version: str
    artifact_path: str
    status: str = "candidate"
    metrics: Optional[Dict[str, float]] = None
    dataset: str = ""
    notes: str = ""
    registered_at: str = field(default_factory=_now)
    history: List[Dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "version": self.version,
            "artifact_path": self.artifact_path,
            "status": self.status,
            "metrics": self.metrics,
            "dataset": self.dataset,
            "notes": self.notes,
            "registered_at": self.registered_at,
            "history": self.history,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "ModelVersion":
        return cls(
            version=str(data["version"]),
            artifact_path=str(data["artifact_path"]),
            status=str(data.get("status", "candidate")),
            metrics=data.get("metrics"),  # type: ignore[arg-type]
            dataset=str(data.get("dataset", "")),
            notes=str(data.get("notes", "")),
            registered_at=str(data.get("registered_at", "")),
            history=list(data.get("history", [])),  # type: ignore[arg-type]
        )


class ModelRegistry:
    """File-backed registry of model versions.

    Args:
        directory: where ``registry.json`` lives (created if missing).
    """

    FILE_NAME = "registry.json"

    def __init__(self, directory: str | Path) -> None:
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._path = self._dir / self.FILE_NAME
        self._lock = threading.Lock()
        self._versions: Dict[str, ModelVersion] = {}
        self._load()

    # -- persistence --------------------------------------------------------
    def _load(self) -> None:
        if self._path.exists():
            data = json.loads(self._path.read_text())
            self._versions = {
                v["version"]: ModelVersion.from_dict(v) for v in data.get("versions", [])
            }

    def _save(self) -> None:
        payload = {"versions": [v.to_dict() for v in self._versions.values()]}
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(self._path)  # atomic rename: no torn registry files

    # -- registration ---------------------------------------------------------
    def register(
        self,
        version: str,
        artifact_path: str,
        metrics: Optional[ModelMetrics] = None,
        dataset: str = "",
        notes: str = "",
    ) -> ModelVersion:
        """Register a new model version as a candidate.

        Raises ValueError on a duplicate version: versions are immutable
        identities -- a retrained model is a new version, not an edit.
        """
        with self._lock:
            if version in self._versions:
                raise ValueError(f"model version {version!r} is already registered")
            record = ModelVersion(
                version=version,
                artifact_path=artifact_path,
                metrics=metrics.to_dict() if metrics else None,
                dataset=dataset,
                notes=notes,
            )
            record.history.append({"at": _now(), "event": "registered", "detail": notes})
            self._versions[version] = record
            self._save()
            return record

    def attach_metrics(self, version: str, metrics: ModelMetrics) -> ModelVersion:
        """Record (or replace) the evaluation metrics for a version."""
        with self._lock:
            record = self._get(version)
            record.metrics = metrics.to_dict()
            record.history.append({"at": _now(), "event": "evaluated", "detail": ""})
            self._save()
            return record

    # -- lifecycle ------------------------------------------------------------
    def _transition(self, version: str, status: str, detail: str = "") -> ModelVersion:
        record = self._get(version)
        record.status = status
        record.history.append({"at": _now(), "event": status, "detail": detail})
        return record

    def mark_challenger(self, version: str) -> ModelVersion:
        with self._lock:
            record = self._transition(version, "challenger")
            self._save()
            return record

    def mark_rejected(self, version: str, reason: str) -> ModelVersion:
        with self._lock:
            record = self._transition(version, "rejected", reason)
            self._save()
            return record

    def promote(self, version: str) -> ModelVersion:
        """Make ``version`` the champion, retiring the previous champion.

        The caller is responsible for running the promotion gate first
        (see EvaluationHarness.decide_promotion); the registry enforces
        only the structural invariant of exactly one champion.
        """
        with self._lock:
            record = self._get(version)
            previous = self.champion()
            if previous is not None and previous.version != version:
                self._transition(previous.version, "retired", f"replaced by {version}")
            self._transition(version, "champion", "promoted")
            self._save()
            return record

    # -- queries ----------------------------------------------------------------
    def _get(self, version: str) -> ModelVersion:
        try:
            return self._versions[version]
        except KeyError:
            raise KeyError(f"unknown model version {version!r}") from None

    def get(self, version: str) -> ModelVersion:
        return self._get(version)

    def list_versions(self, status: Optional[str] = None) -> List[ModelVersion]:
        versions = list(self._versions.values())
        if status is not None:
            versions = [v for v in versions if v.status == status]
        return sorted(versions, key=lambda v: v.registered_at)

    def champion(self) -> Optional[ModelVersion]:
        champs = [v for v in self._versions.values() if v.status == "champion"]
        return champs[0] if champs else None

    def challenger(self) -> Optional[ModelVersion]:
        challengers = self.list_versions(status="challenger")
        return challengers[-1] if challengers else None
