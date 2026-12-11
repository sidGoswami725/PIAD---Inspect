"""Routing policy: explicit routing states for the edge score; thresholds are INPUTS, nothing is tuned here.

Edge score s (higher = more anomalous), finite:
    s <= normal_at_or_below          -> CONFIDENT_NORMAL   (accept at the edge)
    s >  anomaly_above               -> CONFIDENT_ANOMALY  (reject at the edge)
    otherwise                        -> UNCERTAIN          (escalate to the cloud)
No valid edge score                  -> NO_EDGE_SCORE      (escalate; the cloud alone can still decide)
Cloud score c (valid, in time):      c > cloud_tau -> reject, else accept.
Escalated (uncertain) item without a valid cloud verdict (cloud late, unavailable, invalid, backlog full, no time):
    ``on_uncertain_without_cloud`` = "review" (default; user decision 2026-11-12): REVIEW, held for a human
    (basis model_uncertain; never silently accepted), or "edge_fallback": s > fallback_tau -> reject
    (default fallback_tau = normal_at_or_below: every uncertain item is rejected).
No valid score from either model: SYSTEM FAILURE -> ``on_system_failure`` (default "review": hold the item for
    manual inspection). This is never a model verdict: decisions record ``basis = system_failure`` so an
    infrastructure failure is not counted as a detected defect, whatever physical action is configured.

PatchCore-only policy (a category without an edge model): both edge thresholds are None; every item has no edge
score (route NO_EDGE_SCORE) and is decided by the cloud model; without a valid cloud score it is a SYSTEM FAILURE.

``status`` labels the threshold set: "demo" (placeholder, not calibrated; e.g. configs/service/demo.yaml) or
"approved" (a production policy approved through the experiment protocol; none exists yet).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

DECISIONS = ("accept", "reject", "review")
OUTCOMES = ("ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE")
BASES = ("model", "model_fallback", "model_uncertain", "system_failure")
ACTUATOR_COMMANDS = ("PASS", "REJECT", "HOLD_FOR_REVIEW", "SAFE_HOLD")
UNCERTAIN_WITHOUT_CLOUD = ("review", "edge_fallback")
SYSTEM_FAILURE_ACTIONS = ("review", "reject", "accept")
POLICY_STATUSES = ("demo", "approved")


class RouteState(str, Enum):
    CONFIDENT_NORMAL = "confident_normal"
    CONFIDENT_ANOMALY = "confident_anomaly"
    UNCERTAIN = "uncertain"
    NO_EDGE_SCORE = "no_edge_score"


@dataclass(frozen=True)
class RoutingPolicy:
    policy_id: str
    status: str
    normal_at_or_below: float | None      # None (with anomaly_above): PatchCore-only policy, no edge stage
    anomaly_above: float | None
    cloud_tau: float
    fallback_tau: float | None = None
    on_system_failure: str = "review"
    threshold_set_id: str = "unspecified"
    on_uncertain_without_cloud: str = "review"

    def __post_init__(self):
        if self.status not in POLICY_STATUSES:
            raise ValueError(f"status must be one of {POLICY_STATUSES}")
        if self.on_uncertain_without_cloud not in UNCERTAIN_WITHOUT_CLOUD:
            raise ValueError(f"on_uncertain_without_cloud must be one of {UNCERTAIN_WITHOUT_CLOUD}")
        if self.on_system_failure not in SYSTEM_FAILURE_ACTIONS:
            raise ValueError(f"on_system_failure must be one of {SYSTEM_FAILURE_ACTIONS}")
        if (self.normal_at_or_below is None) != (self.anomaly_above is None):
            raise ValueError("normal_at_or_below and anomaly_above are both set, or both None (PatchCore only)")
        vals = (self.cloud_tau,) if self.cloud_only else (self.normal_at_or_below, self.anomaly_above, self.cloud_tau)
        if not all(isinstance(v, (int, float)) and not math.isnan(v) for v in vals):
            raise ValueError("thresholds must be numbers")
        if not self.cloud_only and self.anomaly_above < self.normal_at_or_below:
            raise ValueError("anomaly_above must be >= normal_at_or_below")

    @property
    def cloud_only(self) -> bool:
        return self.normal_at_or_below is None

    @property
    def effective_fallback_tau(self) -> float | None:
        return self.normal_at_or_below if self.fallback_tau is None else self.fallback_tau

    def thresholds(self) -> dict:
        return {"normal_at_or_below": self.normal_at_or_below, "anomaly_above": self.anomaly_above,
                "cloud_tau": self.cloud_tau, "fallback_tau": self.effective_fallback_tau,
                "threshold_set_id": self.threshold_set_id,
                "on_uncertain_without_cloud": self.on_uncertain_without_cloud,
                "on_system_failure": self.on_system_failure, "cloud_only": self.cloud_only}

    def route(self, s: float | None) -> RouteState:
        if self.cloud_only or s is None or not math.isfinite(s):
            return RouteState.NO_EDGE_SCORE
        if s <= self.normal_at_or_below:
            return RouteState.CONFIDENT_NORMAL
        if s > self.anomaly_above:
            return RouteState.CONFIDENT_ANOMALY
        return RouteState.UNCERTAIN

    def cloud_decision(self, c: float) -> str:
        return "reject" if c > self.cloud_tau else "accept"

    def edge_fallback(self, s: float) -> str:
        return "reject" if s > self.effective_fallback_tau else "accept"

    def actuator_command(self, outcome: str) -> str:
        """ACCEPT -> PASS, REJECT -> REJECT, REVIEW -> HOLD_FOR_REVIEW, SYSTEM_FAILURE -> SAFE_HOLD (the physical
        disposition of a system failure follows ``on_system_failure``: review -> SAFE_HOLD, reject -> REJECT,
        accept -> PASS; the outcome stays SYSTEM_FAILURE either way)."""
        if outcome == "SYSTEM_FAILURE":
            return {"review": "SAFE_HOLD", "reject": "REJECT", "accept": "PASS"}[self.on_system_failure]
        return {"ACCEPT": "PASS", "REJECT": "REJECT", "REVIEW": "HOLD_FOR_REVIEW"}[outcome]


def outcome_of(decision: str, basis: str) -> str:
    """Final operational outcome: SYSTEM_FAILURE for basis system_failure, else the decision in upper case."""
    return "SYSTEM_FAILURE" if basis == "system_failure" else decision.upper()
