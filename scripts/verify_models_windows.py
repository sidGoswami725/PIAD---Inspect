#!/usr/bin/env python
"""Real-model verification on the CPU (Windows CPU deployment; also runs on Linux). No mock models.

    .venv\\Scripts\\python.exe scripts\\verify_models_windows.py [--edge-limit N] [--cloud-limit N] [--out FILE]
    (or: powershell -ExecutionPolicy Bypass -File scripts\\test_windows.ps1 -Models)

1. Registry: every entry intact, every checkpoint present, read-only and SHA-256-verified (as the application checks).
2. Edge (EfficientAD-S, the 2 configured categories): load time; batch-1 scores of the stored research images compared
   with the stored scores (predictions/20261110T132615Z_07_predict) using the end-to-end test's tolerance
   (configs/analysis/system_e2e.yaml: edge_rel); batch-1 latency.
3. Cloud (PatchCore serve-v1): the service's own model pool with ALL configured categories (30), shared backbone and
   the start-up self-check (one stored validation image per category, rel. difference <= 1e-5, unchanged); then, for
   the 2 routed categories, scores of stored images compared with the stored evidence scores (cloud_rel) and batch-1
   latency; then the service's request path (temporary file) under repeated requests and an invalid image, checking
   that no temporary file is left behind.
Nothing is changed: thresholds, tolerances and models are the application's. Differences are reported, never hidden.
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")

from piad_ec import PROJECT_ROOT  # noqa: E402
from piad_ec.config import dataset_root, load_yaml  # noqa: E402


def memory_mb() -> dict:
    """Current and peak resident memory of this process (Windows: working set; Linux: RSS)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        gpmi = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        gpmi.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        gpmi(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return {"working_set_mb": round(c.WorkingSetSize / 2**20), "peak_working_set_mb": round(c.PeakWorkingSetSize / 2**20),
                "private_mb": round(c.PagefileUsage / 2**20), "peak_private_mb": round(c.PeakPagefileUsage / 2**20)}
    import resource
    return {"peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)}


def stats(ms: list[float]) -> dict:
    if not ms:
        return {"n": 0}
    s = sorted(ms)
    p95 = s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]
    return {"n": len(s), "median_ms": round(statistics.median(s), 1), "p95_ms": round(p95, 1),
            "max_ms": round(s[-1], 1), "min_ms": round(s[0], 1)}


def stored_scores(run: str, category_key: str) -> list[tuple[str, float, str]]:
    with open(PROJECT_ROOT / "predictions" / run / "image_scores.csv", newline="", encoding="utf-8") as fh:
        return sorted((r["rel_path"], float(r["score"]), r["split"]) for r in csv.DictReader(fh)
                      if r["category_key"] == category_key)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--edge-limit", type=int, default=0, help="stored edge images per category (0 = all)")
    ap.add_argument("--cloud-limit", type=int, default=20, help="stored cloud images per routed category")
    ap.add_argument("--requests", type=int, default=10, help="service-path requests for the temporary-file check")
    ap.add_argument("--out", default=None, help="JSON report (default: data/app/_verification/models-<time>.json)")
    args = ap.parse_args()

    import torch

    from piad_ec.app.config import load_config
    from piad_ec.inference.predictor import HeatmapStore
    from piad_ec.inference_service.__main__ import load_service_config, wanted_models
    from piad_ec.inference_service.models import ModelPool, default_loader
    from piad_ec.model_registry import checkpoint_for, load_registry, verify_entry
    from piad_ec.service.inference import edge_efficientad

    e2e = load_yaml("configs/analysis/system_e2e.yaml")["tolerance"]
    app = load_config("configs/app/default.yaml")                       # environment overrides apply (PIAD_EDGE_DEVICE)
    scfg = load_service_config(None)                                     # PIAD_INFER_DEVICE applies
    root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
    reg = load_registry()
    rep = {"python": sys.version.split()[0], "platform": sys.platform, "torch": torch.__version__,
           "torch_threads": torch.get_num_threads(), "cuda_available": torch.cuda.is_available(),
           "edge_device": app.edge.device, "cloud_device": scfg.get("device"), "tolerance": e2e, "checks": {}}
    ok_all = True

    def check(name: str, ok: bool, detail) -> None:
        nonlocal ok_all
        ok_all &= bool(ok)
        rep["checks"][name] = {"ok": bool(ok), "detail": detail}
        print(f"[{'OK  ' if ok else 'FAIL'}] {name}: {detail if not isinstance(detail, dict) else json.dumps(detail)[:300]}",
              flush=True)

    # 1 registry
    t = time.perf_counter()
    probs = {mid: verify_entry(mid, reg, check_files=True) for mid in reg["models"]}
    check("registry entries and checkpoints (SHA-256, read-only)", not any(probs.values()),
          {"entries": len(probs), "problems": {k: v for k, v in probs.items() if v}, "seconds": round(time.perf_counter() - t, 1)})

    # 2 edge
    hm = HeatmapStore(Path(tempfile.mkdtemp(prefix="piad_verify_hm_")))
    edge_run = "20261110T132615Z_07_predict"
    rep["edge"] = {}
    for cat in app.categories:
        t = time.perf_counter()
        path, sha = checkpoint_for(cat.edge_model, cat.category_key, reg)
        p = edge_efficientad(path, sha, cat.category_key, hm, model_version=cat.edge_model, device=app.edge.device)
        load_s = time.perf_counter() - t
        rows = stored_scores(edge_run, cat.category_key)
        rows = rows[: args.edge_limit] if args.edge_limit else rows
        p.adapter.timed_single(root / rows[0][0])                         # warm-up (as the backend does), not timed
        lat, worst, bad, nonfinite = [], 0.0, [], 0
        for rel, ref, _ in rows:
            pred, ms = p.adapter.timed_single(root / rel)
            lat.append(ms["total"])
            if not (pred.score == pred.score and abs(pred.score) != float("inf")):
                nonfinite += 1
            d = abs(pred.score - ref) / max(abs(ref), 1e-12)
            worst = max(worst, d)
            if d > e2e["edge_rel"]:
                bad.append({"image": rel, "score": pred.score, "stored": ref, "rel_diff": d})
        hm_ok = pred.anomaly_map is not None and pred.anomaly_map.ndim == 2
        r = {"registry_id": cat.edge_model, "device": str(p.adapter.device), "load_s": round(load_s, 2),
             "images": len(rows), "max_rel_diff": worst, "beyond_tolerance": len(bad), "examples": bad[:5],
             "non_finite": nonfinite, "heatmap_shape": list(pred.anomaly_map.shape) if hm_ok else None,
             "latency_total": stats(lat)}
        rep["edge"][cat.category_key] = r
        check(f"edge {cat.category_key}: scores vs stored (rel <= {e2e['edge_rel']})", not bad and not nonfinite and hm_ok,
              {k: r[k] for k in ("device", "load_s", "images", "max_rel_diff", "beyond_tolerance", "latency_total")})
        del p
    rep["memory_after_edge"] = memory_mb()

    # 3 cloud: the service's own pool, all configured categories
    wanted = wanted_models(scfg, reg)
    pool = ModelPool(scfg["role"], wanted, reg, loader=default_loader(scfg.get("device")),
                     share_backbone=bool(scfg.get("share_backbone", True)), self_check=bool(scfg.get("self_check", True)))
    t = time.perf_counter()
    pool.load_all()
    cload = time.perf_counter() - t
    models = [m.public() for m in pool.models.values()]
    sc = [m["self_check"] for m in models]
    rep["cloud"] = {"configured": len(models), "ready": sum(m["status"] == "ready" for m in models), "load_s": round(cload, 1),
                    "per_category": models, "memory_after_load": memory_mb(),
                    "self_check_max_rel_diff": max((s.get("rel_diff", 0.0) for s in sc), default=None)}
    check("cloud: all configured PatchCore categories loaded and self-checked", pool.ready(),
          {"configured": len(models), "ready": rep["cloud"]["ready"], "load_s": round(cload, 1),
           "self_check": {s: sum(x.get("status") == s for x in sc) for s in {x.get("status") for x in sc}},
           "self_check_max_rel_diff": rep["cloud"]["self_check_max_rel_diff"],
           "failed": [(m["category_key"], m["error"]) for m in models if m["status"] != "ready"]})
    shared = {id(m.predictor.adapter.model.feature_extractor) for m in pool.models.values() if m.predictor}
    check("cloud: one shared Wide-ResNet-50-2 feature extractor", len(shared) == 1, {"distinct_feature_extractors": len(shared)})

    rep["cloud_scores"] = {}
    for cat in app.categories:
        cm = pool.models.get(cat.category_key)
        if cm is None or cm.predictor is None:
            check(f"cloud {cat.category_key}: scores vs stored", False, "category not loaded")
            continue
        run = reg["models"][cat.cloud_model]["evidence"]["variant_predict_run"]
        rows = stored_scores(run, cat.category_key)[: args.cloud_limit]
        lat, worst, bad = [], 0.0, []
        for rel, ref, _ in rows:
            pred, ms = cm.predictor.adapter.timed_single(root / rel)
            lat.append(ms["total"])
            d = abs(pred.score - ref) / max(abs(ref), 1e-12)
            worst = max(worst, d)
            if d > e2e["cloud_rel"]:
                bad.append({"image": rel, "score": pred.score, "stored": ref, "rel_diff": d})
        r = {"registry_id": cat.cloud_model, "evidence_run": run, "images": len(rows), "max_rel_diff": worst,
             "beyond_tolerance": len(bad), "examples": bad[:5], "latency_total": stats(lat),
             "heatmap_shape": list(pred.anomaly_map.shape)}
        rep["cloud_scores"][cat.category_key] = r
        check(f"cloud {cat.category_key}: scores vs stored (rel <= {e2e['cloud_rel']})", not bad,
              {k: r[k] for k in ("images", "max_rel_diff", "beyond_tolerance", "latency_total")})

    # service request path: temporary files under repeated requests and an invalid image
    tmpdir = Path(tempfile.gettempdir())
    before = set(tmpdir.glob("piad_inf_*"))
    cat = app.categories[0]
    img = root / stored_scores(reg["models"][cat.cloud_model]["evidence"]["variant_predict_run"], cat.category_key)[0][0]
    data = img.read_bytes()
    statuses, svc_ms = [], []
    for i in range(args.requests):
        t = time.perf_counter()
        rec, amap, _ = pool.predict(cat.category_key, data, img.suffix, f"verify-{i}", f"00000000-0000-4000-8000-{i:012d}", None)
        svc_ms.append((time.perf_counter() - t) * 1e3)
        statuses.append(rec["status"])
    try:
        rec, _, _ = pool.predict(cat.category_key, b"this is not an image", ".png", "verify-bad",
                                 "00000000-0000-4000-8000-999999999999", None)
        bad_status = rec["status"]
    except Exception as e:  # noqa: BLE001
        bad_status = f"raised {type(e).__name__}"
    leftover = sorted(str(p) for p in set(tmpdir.glob("piad_inf_*")) - before)
    rep["service_path"] = {"requests": args.requests, "statuses": statuses, "invalid_image": bad_status,
                           "temp_files_left": leftover, "latency": stats(svc_ms)}
    check("cloud service path: temporary files removed (repeated + invalid image)",
          not leftover and all(s == "ok" for s in statuses) and bad_status != "ok",
          {"ok_requests": statuses.count("ok"), "invalid_image_status": bad_status, "temp_files_left": len(leftover),
           "latency": stats(svc_ms)})

    rep["memory_final"] = memory_mb()
    rep["all_passed"] = ok_all
    out = Path(args.out) if args.out else PROJECT_ROOT / "data" / "app" / "_verification" / f"models-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    print(f"memory: {rep['memory_final']}\nreport: {out}\n{'ALL MODEL CHECKS PASSED' if ok_all else 'SOME MODEL CHECKS FAILED'}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
