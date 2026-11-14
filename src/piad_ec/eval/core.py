"""Shared evaluation primitives: explicit metric results, input validation, score orientation.

Conventions (see docs/EVALUATION_PROTOCOL.md):
* Oriented scores: HIGHER = MORE ANOMALOUS. Models with the opposite convention are converted once,
  with :func:`orient_scores`, before any metric or threshold is computed.
* Labels: 1 = anomalous / defect pixel, 0 = normal.
* A metric is never silently replaced by 0 or NaN. Every value is a :class:`MetricValue` with a status:
    ok          - computed
    undefined   - mathematically undefined for these inputs (e.g. single-class labels, 0/0)
    unavailable - required input missing (e.g. no anomaly maps, no validation scores)
    invalid     - computable but declared invalid by the dataset audit (e.g. Lamp image-level)
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

HIGHER_IS_ANOMALOUS = "higher_is_anomalous"
LOWER_IS_ANOMALOUS = "lower_is_anomalous"
STATUSES = ("ok", "undefined", "unavailable", "invalid")


@dataclass
class MetricValue:
    value: float | None
    status: str = "ok"
    reason: str = ""
    ci: tuple[float, float] | None = None
    extra: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown status {self.status!r}")
        if self.status == "ok" and (self.value is None or not np.isfinite(self.value)):
            raise ValueError("status 'ok' requires a finite value")
        if self.status != "ok" and self.value is not None and self.status != "invalid":
            raise ValueError(f"status {self.status!r} must not carry a value")

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict:
        d = {"value": None if self.value is None else float(self.value), "status": self.status}
        if self.reason:
            d["reason"] = self.reason
        if self.ci is not None:
            d["ci95"] = [float(self.ci[0]), float(self.ci[1])]
        if self.extra:
            d.update(self.extra)
        return d


def ok(v: float, **extra) -> MetricValue:
    return MetricValue(float(v), "ok", extra=extra)


def undefined(reason: str) -> MetricValue:
    return MetricValue(None, "undefined", reason)


def unavailable(reason: str) -> MetricValue:
    return MetricValue(None, "unavailable", reason)


def mark_invalid(m: MetricValue, reason: str) -> MetricValue:
    """Keep the computed value for audit trails but flag it invalid (never aggregated)."""
    return MetricValue(m.value, "invalid", reason, m.ci, dict(m.extra))


def check_scores(scores, name: str = "scores") -> np.ndarray:
    s = np.asarray(scores)
    if s.dtype.kind not in "fiu":
        raise TypeError(f"{name} must be numeric, got dtype {s.dtype}")
    s = s.astype(np.float64, copy=False) if s.dtype.kind != "f" else s
    bad = ~np.isfinite(s)
    if bad.any():
        raise ValueError(f"{name} contains {int(bad.sum())} non-finite values (NaN/inf); refusing to evaluate")
    return s


def check_labels(labels, name: str = "labels") -> np.ndarray:
    y = np.asarray(labels)
    if y.dtype == bool:
        return y.astype(np.int8)
    if y.dtype.kind not in "iu" and not (y.dtype.kind == "f" and np.all(np.mod(y, 1) == 0)):
        raise TypeError(f"{name} must be integer/bool 0/1, got dtype {y.dtype}")
    u = np.unique(y)
    if not set(u.tolist()) <= {0, 1}:
        raise ValueError(f"{name} must contain only 0/1, found {u[:10].tolist()}")
    return y.astype(np.int8)


def check_pair(labels, scores) -> tuple[np.ndarray, np.ndarray]:
    y, s = check_labels(labels), check_scores(scores)
    if y.shape != s.shape:
        raise ValueError(f"labels shape {y.shape} != scores shape {s.shape}")
    if y.size == 0:
        raise ValueError("empty input")
    return y.ravel(), s.ravel()


def orient_scores(scores, direction: str) -> np.ndarray:
    """Return scores in the canonical orientation (higher = more anomalous)."""
    s = check_scores(scores)
    if direction == HIGHER_IS_ANOMALOUS:
        return s
    if direction == LOWER_IS_ANOMALOUS:
        return -s
    raise ValueError(f"unknown score direction {direction!r}")


def counts_at_threshold(labels: np.ndarray, scores: np.ndarray, tau: float) -> dict:
    """Confusion counts for the rule: predict anomalous iff score > tau (strict)."""
    pred = scores > tau
    pos = labels == 1
    tp = int(np.count_nonzero(pred & pos))
    fp = int(np.count_nonzero(pred & ~pos))
    fn = int(np.count_nonzero(~pred & pos))
    tn = int(np.count_nonzero(~pred & ~pos))
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn}


def ratio(num: int, den: int, what: str) -> MetricValue:
    return ok(num / den) if den > 0 else undefined(f"{what}: denominator is 0")


def rates_from_counts(c: dict) -> dict[str, MetricValue]:
    """Precision, recall, F1, FRR (= FPR), escape rate (= 1 - recall), IoU from confusion counts.

    F1 uses the count form 2TP / (2TP + FP + FN) (equal to the harmonic mean when P and R are defined);
    it is 0 when there are positives but none is detected, and undefined only when 2TP + FP + FN = 0.
    """
    tp, fp, fn, tn = c["tp"], c["fp"], c["fn"], c["tn"]
    rec = ratio(tp, tp + fn, "recall (no positives)")
    return {
        "precision": ratio(tp, tp + fp, "precision (no positive predictions)"),
        "recall": rec,
        "f1": ratio(2 * tp, 2 * tp + fp + fn, "F1 (no positives and no positive predictions)"),
        "frr": ratio(fp, fp + tn, "false-rejection rate (no negatives)"),
        "escape_rate": ok(1.0 - rec.value) if rec.ok else undefined("escape rate (no positives)"),
        "iou": ratio(tp, tp + fp + fn, "IoU (no positives and no positive predictions)"),
    }
