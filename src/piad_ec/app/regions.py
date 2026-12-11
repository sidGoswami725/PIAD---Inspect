"""Where a model's anomaly heatmap is highest: connected regions above half of the map's own range, with their position in
the image (3 x 3 grid names), bounding box and area as fractions of the image, and the peak value.

This is a description of the stored heatmap, not a verdict: every heatmap has a hottest region, also the heatmap of a
normal (ACCEPT) part. The decision comes from the image score and the thresholds; the regions only say where the model
saw the largest deviation from the normal training images, which is what an operator would look at first.
"""
from __future__ import annotations

import numpy as np

REL_LEVEL = 0.5          # region = pixels at or above min + 0.5 * (max - min) of the map
MAX_REGIONS = 3


def _where(cx: float, cy: float) -> str:
    v = "top" if cy < 1 / 3 else ("bottom" if cy >= 2 / 3 else "middle")
    h = "left" if cx < 1 / 3 else ("right" if cx >= 2 / 3 else "centre")
    return "centre" if (v, h) == ("middle", "centre") else f"{v} {h}" if v != "middle" else f"middle {h}"


def describe(heatmap: np.ndarray, max_regions: int = MAX_REGIONS) -> dict:
    from scipy import ndimage
    a = np.asarray(heatmap, dtype=np.float32)
    a = np.squeeze(a)
    if a.ndim != 2 or a.size == 0:
        return {"regions": [], "note": "heatmap has an unexpected shape"}
    finite = np.isfinite(a)
    if not finite.any():
        return {"regions": [], "note": "heatmap has no finite values"}
    lo, hi = float(a[finite].min()), float(a[finite].max())
    if hi - lo <= 1e-12:
        return {"regions": [], "peak": hi, "note": "the heatmap is flat (no location stands out)"}
    a = np.where(finite, a, lo)
    level = lo + REL_LEVEL * (hi - lo)
    mask = a >= level
    lab, n = ndimage.label(mask)
    h, w = a.shape
    regs = []
    for i, sl in enumerate(ndimage.find_objects(lab), start=1):
        if sl is None:
            continue
        m = lab[sl] == i
        vals = a[sl][m]
        ys, xs = np.nonzero(m)
        cy = (ys.mean() + sl[0].start + 0.5) / h
        cx = (xs.mean() + sl[1].start + 0.5) / w
        regs.append({"location": _where(cx, cy),
                     "centre": [round(float(cx), 3), round(float(cy), 3)],
                     "bbox": [round(sl[1].start / w, 3), round(sl[0].start / h, 3), round(sl[1].stop / w, 3),
                              round(sl[0].stop / h, 3)],
                     "area_pct": round(100.0 * m.sum() / a.size, 2),
                     "peak": float(vals.max()), "mean": float(vals.mean())})
    regs.sort(key=lambda r: (r["peak"], r["area_pct"]), reverse=True)
    hot = 100.0 * mask.sum() / a.size
    spread = "localised" if hot < 5 else ("moderate" if hot < 20 else "diffuse")
    return {"regions": regs[:max_regions], "region_count": len(regs), "hot_area_pct": round(hot, 2),
            "spread": spread, "peak": hi, "map_min": lo, "level": level,
            "definition": "regions where the heatmap is at or above half of its own range (min-max); positions are "
                          "fractions of the image width / height from the top-left corner"}


def for_prediction(store, heatmap_ref: str | None) -> dict | None:
    """Regions of one stored heatmap (``file://`` URI of a record), or None when there is no readable map."""
    ref = store.ref_from_uri(heatmap_ref) if heatmap_ref else None
    if ref is None:
        return None
    try:
        a = np.load(store.resolve(ref), allow_pickle=False)
    except (OSError, ValueError):
        return None
    return describe(a)
