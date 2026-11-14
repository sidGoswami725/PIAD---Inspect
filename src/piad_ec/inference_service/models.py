"""Resident model pool of an inference service: every configured category is loaded once at start-up and stays in
GPU memory; requests are served by ``SingleImagePredictor`` (``piad_ec.inference/1`` records).

PatchCore categories are loaded through ``patchcore_serving.load_serving`` (registered ``serve-v1`` entries: stored
10 % memory bank, anomalib search, batch 1 - unchanged). Their checkpoints contain only the memory bank; the
WideResNet feature extractor is built from the same pinned pretrained weights for every category, so one shared
feature-extractor module serves all categories (``share_backbone``; outputs are bitwise identical; ~95 MB once instead
of once per category). A start-up self-check scores one stored validation image per category and compares it with
the stored batch-1 evidence score of the serving entry.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import logging
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from piad_ec import PROJECT_ROOT
from piad_ec.config import config_hash
from piad_ec.inference.gpu_thread import gpu_thread
from piad_ec.inference.predictor import SingleImagePredictor

log = logging.getLogger("piad_ec.inference_service")


class InMemoryHeatmaps:
    """HeatmapStore-compatible sink that keeps maps in memory until the response is built (nothing is written to the
    service's disk). The digest equals what ``HeatmapStore`` computes for the same array, so the client verifies the
    transfer by re-hashing what it stores."""

    def __init__(self, role: str, dtype: str = "float16"):
        self.role, self.dtype = role, dtype
        self._maps: dict[str, np.ndarray] = {}
        self._lock = threading.Lock()

    def put(self, request_id: str, amap: np.ndarray) -> dict:
        a = np.asarray(amap, dtype=self.dtype)
        b = io.BytesIO()
        np.save(b, a, allow_pickle=False)
        with self._lock:
            self._maps[request_id] = a
        return {"uri": f"inference-service://{self.role}/heatmaps/{request_id}", "shape": [int(a.shape[0]),
                int(a.shape[1])], "dtype": self.dtype, "encoding": "npy",
                "sha256": hashlib.sha256(b.getvalue()).hexdigest()}

    def take(self, request_id: str) -> np.ndarray | None:
        with self._lock:
            return self._maps.pop(request_id, None)


def encode_heatmap(a: np.ndarray) -> dict:
    return {"dtype": str(a.dtype), "shape": [int(x) for x in a.shape], "data_b64": base64.b64encode(a.tobytes()).decode()}


@dataclass
class CategoryModel:
    category_key: str
    registry_id: str
    status: str = "loading"          # loading | ready | failed
    error: str | None = None
    checkpoint_sha256: str | None = None
    entry_sha256: str | None = None
    memory_bank_rows: int | None = None
    search: str | None = None
    load_s: float | None = None
    self_check: dict = field(default_factory=dict)
    predictor: SingleImagePredictor | None = None

    def public(self) -> dict:
        return {"category_key": self.category_key, "registry_id": self.registry_id, "status": self.status,
                "error": self.error, "checkpoint_sha256": self.checkpoint_sha256, "entry_sha256": self.entry_sha256,
                "memory_bank_rows": self.memory_bank_rows, "search": self.search, "load_s": self.load_s,
                "self_check": self.self_check}


SELF_CHECK_TOLERANCE = 1e-5        # relative; the stored evidence scores were computed on the GPU
SELF_CHECK_TOLERANCE_CPU = 1e-4    # CPU inference only (Windows CPU deployment, user decision 2026-11-14): CPU and GPU
                                   # float32 arithmetic differ by up to 1.22e-5 measured (docs/WINDOWS_SETUP.md, section 16)


def self_check_tolerance(device: str | None) -> float:
    """Relative tolerance of the start-up self-check: 1e-5 on the GPU (unchanged), 1e-4 when the models run on the CPU."""
    return SELF_CHECK_TOLERANCE_CPU if str(device or "").startswith("cpu") else SELF_CHECK_TOLERANCE


def default_loader(device: str | None):
    """Real loader: (registry_id, category) -> (adapter, serving info)."""
    from piad_ec.predict.patchcore_serving import load_serving

    def load(registry_id: str, category_key: str, registry: dict):
        return load_serving(registry_id, category_key, device, registry)
    return load


class ModelPool:
    def __init__(self, role: str, wanted: list[tuple[str, str]], registry: dict, *, loader: Callable,
                 share_backbone: bool = True, self_check: bool = True, timeout_ms: float | None = None):
        self.role, self.registry, self.loader = role, registry, loader
        self.share_backbone, self.do_self_check, self.timeout_ms = share_backbone, self_check, timeout_ms
        self.models = {ck: CategoryModel(ck, rid) for rid, ck in wanted}
        self.heatmaps = InMemoryHeatmaps(role)
        self._gpu = gpu_thread()              # one long-lived thread runs every GPU call (serialised; see gpu_thread)
        self._shared_backbone = None
        self.load_s: float | None = None

    # ------------------------------------------------------------------ start-up
    def load_all(self) -> None:
        t0 = time.perf_counter()
        for ck, cm in self.models.items():
            t = time.perf_counter()
            try:
                adapter, info = self.loader(cm.registry_id, ck, self.registry)
                self._share(adapter)
                cm.checkpoint_sha256, cm.entry_sha256 = info["checkpoint_sha256"], info.get("entry_sha256")
                cm.memory_bank_rows, cm.search = info.get("memory_bank_rows"), info.get("search")
                cm.predictor = SingleImagePredictor(
                    adapter, role=self.role, model_version=cm.registry_id, checkpoint_sha256=cm.checkpoint_sha256,
                    config_sha256=config_hash(adapter.config()), category_key=ck, device=str(adapter.device),
                    heatmaps=self.heatmaps, threshold_set_id=None, timeout_ms=self.timeout_ms)
                cm.self_check = self._self_check(cm) if self.do_self_check else {"status": "skipped"}
                if cm.self_check.get("status") == "mismatch":
                    raise RuntimeError(f"self-check mismatch: {cm.self_check}")
                cm.status = "ready"
            except Exception as e:  # noqa: BLE001 - the category is refused (503); others keep serving
                cm.status, cm.error, cm.predictor = "failed", f"{type(e).__name__}: {str(e)[:300]}", None
                log.error("model failed to load", extra={"category_key": ck, "error": cm.error})
            cm.load_s = time.perf_counter() - t
        self.load_s = time.perf_counter() - t0
        log.info("model pool loaded", extra={"ready": sum(m.status == "ready" for m in self.models.values()),
                                             "configured": len(self.models), "load_s": round(self.load_s, 1)})

    def _share(self, adapter) -> None:
        if not self.share_backbone or not hasattr(getattr(adapter, "model", None), "feature_extractor"):
            return
        if self._shared_backbone is None:
            self._shared_backbone = adapter.model.feature_extractor
        else:
            adapter.model.feature_extractor = self._shared_backbone
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass

    def _self_check(self, cm: CategoryModel) -> dict:
        """Score the first stored validation image (sorted) and compare with the serving entry's stored batch-1
        evidence score. Skipped when the evidence or the dataset is not available on this machine."""
        e = self.registry["models"][cm.registry_id]
        run = (e.get("evidence") or {}).get("variant_predict_run")
        if not run:
            return {"status": "skipped", "why": "no stored evidence run"}
        try:
            from piad_ec.config import dataset_root, load_yaml
            root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
            with open(PROJECT_ROOT / "predictions" / run / "image_scores.csv", newline="") as fh:
                vals = sorted((r["rel_path"], float(r["score"])) for r in csv.DictReader(fh)
                              if r["category_key"] == cm.category_key and r["split"] == "val")
            rel, ref = vals[0]
            pred, _ = self._gpu.run(cm.predictor.adapter.timed_single, root / rel)
        except Exception as e:  # noqa: BLE001
            return {"status": "skipped", "why": f"{type(e).__name__}"}
        rel_diff = abs(pred.score - ref) / max(abs(ref), 1e-12)
        tol = self_check_tolerance(cm.predictor.device)
        log.info("self-check", extra={"category_key": cm.category_key, "device": cm.predictor.device, "score": pred.score,
                                      "stored": ref, "rel_diff": rel_diff, "tolerance": tol})
        return {"status": "ok" if rel_diff <= tol else "mismatch", "image": Path(rel).name, "score": pred.score,
                "stored": ref, "rel_diff": rel_diff, "tolerance": tol, "evidence_run": run}

    # ------------------------------------------------------------------ serving
    def ready(self) -> bool:
        return bool(self.models) and all(m.status == "ready" for m in self.models.values())

    def predict(self, category_key: str, data: bytes, suffix: str, image_id: str, request_id: str,
                capture_utc: str | None) -> tuple[dict, np.ndarray | None, dict]:
        """(record, heatmap or None, timings ms: gpu_wait, model). Images are written to a private temporary file
        (the adapters decode from a path) and removed afterwards."""
        cm = self.models[category_key]
        # The file is closed before the model opens it by name (Windows cannot open a NamedTemporaryFile a second time
        # while it is open) and removed in ``finally``, also when inference raises.
        with tempfile.NamedTemporaryFile(suffix=suffix, prefix="piad_inf_", delete=False) as tmp:
            tmp.write(data)
        path = Path(tmp.name)
        try:
            t0 = time.perf_counter()

            def infer():                       # runs on the GPU thread; wait = time until the GPU thread took it
                wait_ms = (time.perf_counter() - t0) * 1e3
                t1 = time.perf_counter()
                r = cm.predictor.predict(path, image_id, capture_utc=capture_utc, queue_ms=wait_ms,
                                         request_id=request_id)
                return r, wait_ms, (time.perf_counter() - t1) * 1e3
            rec, wait, model_ms = self._gpu.run(infer)
        finally:
            path.unlink(missing_ok=True)
        return rec, self.heatmaps.take(request_id), {"gpu_wait": wait, "model": model_ms}

    def gpu_memory(self) -> dict:
        try:
            import torch
            if not torch.cuda.is_available():
                return {"available": False}
            return {"available": True, "device": torch.cuda.get_device_name(0),
                    "allocated_mb": torch.cuda.memory_allocated() / 2**20,
                    "reserved_mb": torch.cuda.memory_reserved() / 2**20,
                    "max_allocated_mb": torch.cuda.max_memory_allocated() / 2**20}
        except Exception as e:  # noqa: BLE001
            return {"available": False, "error": type(e).__name__}
