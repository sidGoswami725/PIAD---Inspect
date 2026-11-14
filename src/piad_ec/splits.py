"""Protocol / split construction (pure functions; used by scripts/03_make_splits.py and tests).

Official protocol : the PIAD folders exactly as published.
Corrected protocol: official data with three documented, label-free corrections:
  1. remove training images that are viewpoint-matched by any test image (see leakage rule);
  2. collapse pixel-identical duplicate test images (keep one copy; drop all on label conflict);
  3. mark categories whose good/defective test images differ in native resolution as
     image_level_valid = False (data stay in the split; only the flag changes).
Every official image appears in the corrected manifest with an explicit role and reason.
"""
from __future__ import annotations

import collections
import csv
import zlib
from pathlib import Path

import numpy as np

ROLE_TRAIN = "train"
ROLE_TEST = "test"
ROLE_EX_TRAIN = "excluded_train_viewpoint_match"
ROLE_EX_DUP = "excluded_test_duplicate"
ROLE_EX_CONFLICT = "excluded_test_label_conflict"

SPLIT_FIELDS = ["rel_path", "category_key", "domain", "lighting", "category", "role", "subset", "label",
                "mask_rel_path", "width", "height", "pixel_sha256", "reason"]


def read_csv(path: str | Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_csv(path: str | Path, rows: list[dict], fields: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def official_split(manifest: list[dict]) -> list[dict]:
    rows = []
    for r in manifest:
        row = {k: r.get(k, "") for k in SPLIT_FIELDS}
        row["role"] = ROLE_TRAIN if r["split"] == "train" else ROLE_TEST
        row["reason"] = "official"
        rows.append(row)
    return sorted(rows, key=lambda x: x["rel_path"])


def viewpoint_matches(D_test_train: np.ndarray, D_train_train: np.ndarray, ratio: float) -> np.ndarray:
    """Boolean (n_test, n_train): test q matches train j if D[q,j]==0 or D[q,j] < ratio * d_ref[j].

    d_ref[j] = distance from training image j to its nearest OTHER training image. Label-free.
    """
    Dtt = D_train_train.astype(np.float64).copy()
    np.fill_diagonal(Dtt, np.inf)
    d_ref = Dtt.min(axis=0)
    D = D_test_train.astype(np.float64)
    return (D == 0) | ((d_ref[None, :] > 0) & (D < ratio * d_ref[None, :]))


def load_nn_cache(cache_dir: Path, category_key: str) -> dict:
    z = np.load(cache_dir / (category_key.replace("/", "__") + ".npz"))
    return {k: z[k] for k in z.files}


def corrected_split(official: list[dict], cache_dir: Path, ratio: float,
                    dedupe_test: bool = True, flag_resolution: bool = True) -> tuple[list[dict], dict]:
    by_cat = collections.defaultdict(list)
    for r in official:
        by_cat[r["category_key"]].append(dict(r))
    out, cat_info = [], {}
    for ck in sorted(by_cat):
        rows = by_cat[ck]
        nn = load_nn_cache(cache_dir, ck)
        train_names = [str(x) for x in nn["train"]]
        test_names = [str(x) for x in nn["test"]]
        M = viewpoint_matches(nn["D_test_train"], nn["D_train_train"], ratio)
        matched_by = {train_names[j]: [test_names[q] for q in np.where(M[:, j])[0]] for j in range(len(train_names))}
        info = {"n_train_excluded": 0, "image_level_valid": True, "image_level_invalid_reason": "",
                "n_test_dup_removed": 0, "n_test_conflict_removed": 0}
        # 1. training images matched by any test image
        for r in rows:
            if r["role"] == ROLE_TRAIN and matched_by.get(r["rel_path"]):
                m = matched_by[r["rel_path"]]
                r["role"] = ROLE_EX_TRAIN
                r["reason"] = (f"matched by {len(m)} test image(s), e.g. {m[0]}")
                info["n_train_excluded"] += 1
            elif r["role"] == ROLE_TRAIN:
                r["reason"] = "kept"
        # 2. pixel-identical duplicate test images
        if dedupe_test:
            groups = collections.defaultdict(list)
            for r in rows:
                if r["role"] == ROLE_TEST and r["pixel_sha256"]:
                    groups[r["pixel_sha256"]].append(r)
            for g in groups.values():
                if len(g) < 2:
                    continue
                g.sort(key=lambda x: x["rel_path"])
                if len({x["label"] for x in g}) > 1:
                    for x in g:
                        x["role"] = ROLE_EX_CONFLICT
                        x["reason"] = "pixel-identical test images with conflicting labels: " + \
                                      ";".join(y["rel_path"] for y in g)
                        info["n_test_conflict_removed"] += 1
                else:
                    for x in g[1:]:
                        x["role"] = ROLE_EX_DUP
                        x["reason"] = f"pixel-identical duplicate of {g[0]['rel_path']}"
                        info["n_test_dup_removed"] += 1
        for r in rows:
            if r["role"] == ROLE_TEST and not r["reason"].startswith("pixel"):
                r["reason"] = "kept"
        # 3. resolution mismatch between good and defective test images (metadata only)
        if flag_resolution:
            gs = {(r["width"], r["height"]) for r in rows if r["role"] == ROLE_TEST and str(r["label"]) == "0"}
            bs = {(r["width"], r["height"]) for r in rows if r["role"] == ROLE_TEST and str(r["label"]) == "1"}
            if gs and bs and gs != bs:
                info["image_level_valid"] = False
                info["image_level_invalid_reason"] = (f"test-good resolutions {sorted(gs)} differ from "
                                                      f"test-defective resolutions {sorted(bs)}")
        n_off = sum(1 for r in rows if r["role"] in (ROLE_TRAIN, ROLE_EX_TRAIN))
        info["n_train_official"] = n_off
        info["n_train_corrected"] = n_off - info["n_train_excluded"]
        cat_info[ck] = info
        out += rows
    return sorted(out, key=lambda x: x["rel_path"]), cat_info


def category_seed(seed: int, category_key: str) -> int:
    """Deterministic per-category seed (Python's hash() is salted, so crc32 is used)."""
    return (seed * 1_000_003 + zlib.crc32(category_key.encode())) % (2**32)


def viewpoint_block_validation(train_names: list[str], centres: dict[str, np.ndarray], fraction: float,
                               seed: int, category_key: str) -> dict[str, dict]:
    """Hold out one contiguous block of camera viewpoints from the TRAINING images.

    An anchor view is chosen with a seeded RNG among images that have a pose; the anchor and its
    nearest neighbours by camera-centre distance form the validation block of
    round(fraction * len(train_names)) images. Images without a pose always stay in 'fit'.
    """
    posed = sorted(n for n in train_names if n in centres)
    n_val = int(round(fraction * len(train_names)))
    out = {n: {"role": "fit_no_pose" if n not in centres else "fit", "dist_to_anchor": "", "anchor": ""}
           for n in train_names}
    if not posed or n_val == 0:
        return out
    rng = np.random.default_rng(category_seed(seed, category_key))
    anchor = posed[int(rng.integers(len(posed)))]
    c0 = centres[anchor]
    dists = {n: float(np.linalg.norm(centres[n] - c0)) for n in posed}
    ranked = sorted(posed, key=lambda n: (dists[n], n))
    val = set(ranked[:min(n_val, len(posed))])
    for n in posed:
        out[n] = {"role": "val" if n in val else "fit", "dist_to_anchor": round(dists[n], 6), "anchor": anchor}
    return out
