"""Label-free view of a protocol for model fitting and prediction.

``CategorySplit`` holds only image identifiers (dataset-relative paths). Test labels, defect subsets and
mask paths are deliberately NOT read, so nothing downstream of this module can use them for training,
model selection or thresholds. Labels are only ever read by the evaluator (piad_ec.eval.evaluator).

Fit images  = training images of the protocol whose validation role is ``fit`` or ``fit_no_pose``.
Val images  = training images whose validation role is ``val`` (viewpoint block; normals only).
Test images = images with role ``test`` in the protocol manifest (good and defective, unlabelled here).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from piad_ec.splits import ROLE_TEST, ROLE_TRAIN, read_csv

FIT_ROLES = ("fit", "fit_no_pose")
VAL_ROLE = "val"
SPLITS = ("val", "test")  # splits that receive predictions (fit images are never scored)


@dataclass(frozen=True)
class CategorySplit:
    protocol: str
    category_key: str
    domain: str
    lighting: str
    fit: tuple[str, ...]
    val: tuple[str, ...]
    test: tuple[str, ...]

    def expected(self, split: str) -> tuple[str, ...]:
        if split not in SPLITS:
            raise ValueError(f"unknown prediction split {split!r} (expected one of {SPLITS})")
        return getattr(self, split)


def load_category_splits(protocol: str, split_csv: str | Path, val_csv: str | Path,
                         categories: list[str] | None = None) -> dict[str, CategorySplit]:
    """Build label-free fit/val/test lists per category, with integrity checks.

    Raises if: a validation-manifest row is not a training image of the protocol; a training image has no
    validation role; any image appears in more than one of fit/val/test; a requested category is unknown.
    """
    rows = read_csv(split_csv)
    roles = {r["rel_path"]: r for r in read_csv(val_csv)}
    meta: dict[str, tuple[str, str]] = {}
    fit: dict[str, list[str]] = {}
    val: dict[str, list[str]] = {}
    test: dict[str, list[str]] = {}
    train_paths = set()
    for r in rows:  # only rel_path, category_key, domain, lighting, role are read
        ck = r["category_key"]
        meta.setdefault(ck, (r["domain"], r["lighting"]))
        if r["role"] == ROLE_TEST:
            test.setdefault(ck, []).append(r["rel_path"])
        elif r["role"] == ROLE_TRAIN:
            train_paths.add(r["rel_path"])
            v = roles.get(r["rel_path"])
            if v is None:
                raise ValueError(f"training image {r['rel_path']} has no role in {val_csv}")
            if v["category_key"] != ck:
                raise ValueError(f"category mismatch for {r['rel_path']}: {ck} vs {v['category_key']}")
            if v["role"] in FIT_ROLES:
                fit.setdefault(ck, []).append(r["rel_path"])
            elif v["role"] == VAL_ROLE:
                val.setdefault(ck, []).append(r["rel_path"])
            else:
                raise ValueError(f"unknown validation role {v['role']!r} for {r['rel_path']}")
    extra = set(roles) - train_paths
    if extra:
        raise ValueError(f"{len(extra)} validation-manifest rows are not training images of protocol "
                         f"{protocol}, e.g. {sorted(extra)[:3]}")
    keys = sorted(meta)
    if categories is not None:
        unknown = sorted(set(categories) - set(keys))
        if unknown:
            raise ValueError(f"unknown categories for protocol {protocol}: {unknown}")
        keys = [k for k in keys if k in set(categories)]
    out: dict[str, CategorySplit] = {}
    for ck in keys:
        f, v, t = (tuple(sorted(d.get(ck, []))) for d in (fit, val, test))
        for a, b, name in ((f, v, "fit/val"), (f, t, "fit/test"), (v, t, "val/test")):
            both = set(a) & set(b)
            if both:
                raise ValueError(f"{ck}: {len(both)} images in both {name}, e.g. {sorted(both)[:3]}")
        if not f:
            raise ValueError(f"{ck}: no fit images")
        out[ck] = CategorySplit(protocol, ck, meta[ck][0], meta[ck][1], f, v, t)
    return out


def select_categories(all_keys: list[str], spec: str | None) -> list[str]:
    """``spec``: None/'all' | 'Real' | 'Sim' | comma-separated category keys (e.g. 'Real/CL/01Valve')."""
    if spec in (None, "", "all"):
        return list(all_keys)
    if spec in ("Real", "Sim"):
        return [k for k in all_keys if k.split("/")[0] == spec]
    keys = [s.strip() for s in spec.split(",") if s.strip()]
    unknown = sorted(set(keys) - set(all_keys))
    if unknown:
        raise ValueError(f"unknown categories: {unknown}")
    return keys
