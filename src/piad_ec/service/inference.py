"""Inference adapters for the coordinator: real models (through ``piad_ec.inference.SingleImagePredictor``) and mocks.

Model-specific code stays in ``piad_ec.predict``; this module only wires a predictor to the ``Inference`` port.
Real-model builders import torch / anomalib lazily.
"""
from __future__ import annotations

import hashlib
import random
import threading
import time
from pathlib import Path

from piad_ec.inference.gpu_thread import gpu_thread
from piad_ec.inference.record import make_record, new_request_id, utc_now
from piad_ec.service.ports import Frame


class PredictorInference:
    """Adapts a ``SingleImagePredictor`` (one per category / model) to the ``Inference`` port."""

    def __init__(self, role: str, predictors: dict):
        self.role = role
        self._pred = predictors          # category_key -> SingleImagePredictor
        self._gpu = gpu_thread()         # one GPU model instance: calls run (serialised) on the long-lived GPU thread

    def predict(self, frame: Frame, image_id: str, queue_ms: float | None = None) -> dict:
        p = self._pred.get(frame.category_key)
        if p is None:
            raise KeyError(f"{self.role}: no model for category {frame.category_key}")
        return self._gpu.run(p.predict, frame.image_path, image_id, capture_utc=frame.capture_utc, queue_ms=queue_ms)


def edge_efficientad(checkpoint: str | Path, checkpoint_sha256: str, category_key: str, heatmaps, *,
                     model_version: str, timeout_ms: float | None = None, device: str | None = None,
                     threshold_set_id: str | None = None):
    """EfficientAD-S edge predictor from a saved (pilot) checkpoint; the checkpoint hash is verified."""
    from piad_ec import model_config
    from piad_ec.config import config_hash, load_yaml
    from piad_ec.data.imageio import sha256_file
    from piad_ec.inference.predictor import SingleImagePredictor
    from piad_ec.predict.factory import build_factory
    if sha256_file(Path(checkpoint)) != checkpoint_sha256:
        raise ValueError(f"{checkpoint}: SHA-256 differs from {checkpoint_sha256}")
    cfg = load_yaml(model_config("efficientad.yaml"))
    factory, _ = build_factory(cfg, int(cfg.get("seed", 0)), load_yaml(model_config("weights.yaml")), device)
    m = factory(None)
    m.load(Path(checkpoint))
    return SingleImagePredictor(m, role="edge", model_version=model_version, checkpoint_sha256=checkpoint_sha256,
                                config_sha256=config_hash(m.config()), category_key=category_key, device=str(m.device),
                                heatmaps=heatmaps, threshold_set_id=threshold_set_id, timeout_ms=timeout_ms)


def cloud_patchcore(model_id: str, category_key: str, heatmaps, *, timeout_ms: float | None = None,
                    device: str | None = None, threshold_set_id: str | None = None):
    """PatchCore cloud predictor from a registered serving entry (e.g. patchcore-256-v1/real/corrected/serve-v1)."""
    from piad_ec.config import config_hash
    from piad_ec.inference.predictor import SingleImagePredictor
    from piad_ec.predict.patchcore_serving import load_serving
    m, info = load_serving(model_id, category_key, device)
    return SingleImagePredictor(m, role="cloud", model_version=model_id, checkpoint_sha256=info["checkpoint_sha256"],
                                config_sha256=config_hash(m.config()), category_key=category_key, device=str(m.device),
                                heatmaps=heatmaps, threshold_set_id=threshold_set_id, timeout_ms=timeout_ms)


class MockInference:
    """Deterministic stand-in for a model: score from ``score_fn(frame)``, configurable latency and failures.

    ``mode`` (or a function frame -> mode): 'ok' (valid record), 'error' (error record), 'raise' (connection-style
    exception), and invalid outputs: 'missing_score' (status ok, score null), 'non_finite' (NaN score),
    'wrong_item' (another image id), 'wrong_role', 'missing_field' (no model field), 'not_a_record' (None).
    Latency is real (time.sleep) so deadline and late-result handling are exercised."""

    def __init__(self, role: str, score_fn, latency_s: float | callable = 0.0, mode: str | callable = "ok",
                 name: str = "mock", seed: int = 0, heatmaps=None):
        self.role, self.score_fn, self.latency_s, self.mode, self.name = role, score_fn, latency_s, mode, name
        self.heatmaps = heatmaps  # optional HeatmapStore: stores a deterministic synthetic map (tests of map handling)
        self._rng = random.Random(seed)
        self.calls = 0
        h = hashlib.sha256(f"{name}:{role}".encode()).hexdigest()
        self.model = {"name": name, "version": f"{name}-v0 (MOCK)", "checkpoint_sha256": h, "config_sha256": h}

    def predict(self, frame: Frame, image_id: str, queue_ms: float | None = None) -> dict:
        self.calls += 1
        received = utc_now()
        lat = self.latency_s(frame) if callable(self.latency_s) else self.latency_s
        mode = self.mode(frame) if callable(self.mode) else self.mode
        t0 = time.perf_counter()
        if lat:
            time.sleep(lat)
        if mode == "raise":
            raise ConnectionError(f"{self.role} mock unavailable")
        total = (time.perf_counter() - t0) * 1e3
        common = dict(image_id=image_id, role=self.role, model=self.model, category_key=frame.category_key,
                      device="mock", received_utc=received, capture_utc=frame.capture_utc, request_id=new_request_id())
        if mode == "error":
            return make_record(**common, status="error", timing_ms={"queue": queue_ms, "total": total},
                               error={"code": "mock_error", "message": "simulated model failure", "retryable": True})
        score = float(self.score_fn(frame))
        hm = None
        if self.heatmaps is not None and mode == "ok":
            import numpy as np
            hm = self.heatmaps.put(common["request_id"], np.outer(np.linspace(0, 1, 32), np.ones(32)) * score)
        rec = make_record(**common, status="ok", score=score, heatmap=hm,
                          timing_ms={"queue": queue_ms, "inference": total, "total": total})
        if mode == "ok":
            return rec
        if mode == "not_a_record":
            return None
        bad = {"missing_score": {"score": None}, "non_finite": {"score": float("nan")},
               "wrong_item": {"image_id": f"not-{image_id}"},
               "wrong_role": {"role": "cloud" if self.role == "edge" else "edge"}}
        if mode in bad:
            return {**rec, **bad[mode]}
        if mode == "missing_field":
            return {k: v for k, v in rec.items() if k != "model"}
        raise ValueError(f"unknown mock mode {mode!r}")
