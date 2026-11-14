"""Single-image inference wrapper producing ``piad_ec.inference/1`` records for any adapter with ``timed_single``."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import numpy as np
from PIL import UnidentifiedImageError

from piad_ec.inference.record import make_record, new_request_id, utc_now


class HeatmapStore:
    """Writes heatmaps as float16 ``.npy`` files and returns references; heatmaps are never put into records."""

    def __init__(self, root: str | Path, dtype: str = "float16"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.dtype = dtype

    def put(self, request_id: str, amap: np.ndarray) -> dict:
        a = np.asarray(amap, dtype=self.dtype)
        p = self.root / f"{request_id}.npy"
        if p.exists():
            raise FileExistsError(f"{p} exists")
        np.save(p, a, allow_pickle=False)
        return {"uri": p.resolve().as_uri(), "shape": [int(a.shape[0]), int(a.shape[1])], "dtype": self.dtype,
                "encoding": "npy", "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


class SingleImagePredictor:
    """One image in, one validated record out. Errors and deadline overruns are explicit statuses, never exceptions."""

    def __init__(self, adapter, *, role: str, model_version: str, checkpoint_sha256: str, config_sha256: str,
                 category_key: str, device: str, heatmaps: HeatmapStore | None, threshold_set_id: str | None = None,
                 timeout_ms: float | None = None):
        self.adapter, self.role, self.category_key, self.device = adapter, role, category_key, device
        self.model = {"name": adapter.name, "version": model_version, "checkpoint_sha256": checkpoint_sha256,
                      "config_sha256": config_sha256}
        self.heatmaps, self.threshold_set_id, self.timeout_ms = heatmaps, threshold_set_id, timeout_ms

    def predict(self, image_path: str | Path, image_id: str, capture_utc: str | None = None,
                queue_ms: float | None = None, request_id: str | None = None) -> dict:
        """``request_id``: caller-chosen UUID4 (e.g. sent by a remote client so it can match the reply); generated
        when omitted."""
        rid, received = request_id or new_request_id(), utc_now()
        common = dict(image_id=image_id, role=self.role, model=self.model, category_key=self.category_key,
                      device=self.device, received_utc=received, capture_utc=capture_utc, request_id=rid,
                      threshold_set_id=self.threshold_set_id)
        t0 = time.perf_counter()
        try:
            pred, ms = self.adapter.timed_single(Path(image_path))
        except (FileNotFoundError, UnidentifiedImageError, OSError) as e:
            return make_record(**common, status="rejected_input", timing_ms={"queue": queue_ms, "total": (time.perf_counter() - t0) * 1e3},
                               error={"code": "unreadable_image", "message": f"{type(e).__name__}: {e}", "retryable": False})
        except Exception as e:  # noqa: BLE001 - any model failure becomes an explicit error record
            return make_record(**common, status="error", timing_ms={"queue": queue_ms, "total": (time.perf_counter() - t0) * 1e3},
                               error={"code": "inference_exception", "message": f"{type(e).__name__}: {e}", "retryable": True})
        timing = {**ms, "queue": queue_ms}
        if self.timeout_ms is not None and ms["total"] + (queue_ms or 0.0) > self.timeout_ms:
            return make_record(**common, status="timeout", timing_ms=timing,
                               error={"code": "deadline_exceeded", "retryable": False,
                                      "message": f"{ms['total'] + (queue_ms or 0.0):.1f} ms > budget {self.timeout_ms:.1f} ms"})
        if not np.isfinite(pred.score) or (pred.anomaly_map is not None and not np.isfinite(pred.anomaly_map).all()):
            return make_record(**common, status="error", timing_ms=timing,
                               error={"code": "non_finite_output", "message": "score or heatmap not finite", "retryable": False})
        t1 = time.perf_counter()
        hm = self.heatmaps.put(rid, pred.anomaly_map) if (self.heatmaps is not None and pred.anomaly_map is not None) else None
        timing["postprocess"] = ms["postprocess"] + (time.perf_counter() - t1) * 1e3
        timing["total"] = ms["total"] + (time.perf_counter() - t1) * 1e3
        return make_record(**common, status="ok", score=float(pred.score), heatmap=hm, timing_ms=timing)
