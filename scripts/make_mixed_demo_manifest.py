#!/usr/bin/env python
"""Write the manifest of the mixed-product demo folder (data/demo/mixed-line-v1.manifest.csv) from YOUR copy of the
PIAD dataset. The images themselves are copied by scripts/restore_demo_folders.py (the PIAD licence is unclear, so the
release ships manifests only, never the images).

Selection (deterministic; the dataset is only read):
  * every inspectable category of the PIAD dataset (30: Real and Sim, closed-loop and in-line);
  * per category one normal test image (``test/good*``) and two anomalous test images of two different defect types
    (the first two defect folders in name order); within a folder the image in the middle of the sorted list;
  * order: round-robin over the categories, so the line shows a different product with every image; the choice of
    normal / defect image is rotated per category, so every round mixes normal and defective parts;
  * the category of every image is stored in the manifest (``category_key``); a session started with category
    "Automatic" takes each image's category from there, so the category shown always matches the image.

Usage:  .venv\\Scripts\\python.exe scripts\\make_mixed_demo_manifest.py   then   scripts\\restore_demo_folders.py
"""
from __future__ import annotations

import csv
import hashlib
import re
import sys

from piad_ec import PROJECT_ROOT
from piad_ec.config import dataset_root, load_yaml

NAME = "mixed-line-v1"
EXT = (".png", ".jpg", ".jpeg", ".bmp")


def _sorted_images(d):
    return sorted((p for p in d.iterdir() if p.is_file() and p.suffix.lower() in EXT), key=lambda p: p.name)


def pick(cat_dir):
    test = cat_dir / "test"
    if not test.is_dir():
        return None
    subs = sorted((p for p in test.iterdir() if p.is_dir()), key=lambda p: p.name)
    good = [p for p in subs if p.name.lower().startswith("good")]
    bad = [p for p in subs if not p.name.lower().startswith("good")]
    out = []
    for kind, folder in [("normal", good[0] if good else None)] + [("defect", b) for b in bad[:2]]:
        if folder is None:
            continue
        imgs = _sorted_images(folder)
        if imgs:
            out.append((kind, folder.name, imgs[len(imgs) // 2]))
    return out


def main() -> int:
    root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
    cats = []
    for dom in ("Real", "Sim"):
        for typ in ("CL", "IL"):
            base = root / dom / typ
            if base.is_dir():
                cats += sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name)
    chosen = {}
    for c in cats:
        key = c.relative_to(root).as_posix()
        sel = pick(c)
        if sel:
            chosen[key] = sel
    if len(chosen) < 2:
        print("ERROR: fewer than two categories with test images were found", file=sys.stderr)
        return 1
    rows, n = [], 0
    rounds = max(len(v) for v in chosen.values())
    for i in range(rounds):
        for j, (key, sel) in enumerate(chosen.items()):
            if i >= len(sel):
                continue
            kind, label, src = sel[(i + j) % len(sel)]          # rotated: every round mixes normal and defect images
            n += 1
            slug = re.sub(r"[^A-Za-z0-9]+", "-", key).strip("-")
            file = f"{n:03d}_{slug}_{kind}{src.suffix.lower()}"
            rows.append({"file": file, "source_rel_path": src.relative_to(root).as_posix(), "category_key": key,
                         "expected": kind, "label": label,
                         "sha256": hashlib.sha256(src.read_bytes()).hexdigest()})
    out = PROJECT_ROOT / "data" / "demo" / f"{NAME}.manifest.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["file", "source_rel_path", "category_key", "expected", "label", "sha256"],
                           lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    size = sum((root / r["source_rel_path"]).stat().st_size for r in rows)
    print(f"{out.relative_to(PROJECT_ROOT).as_posix()}: {len(rows)} images, {len(chosen)} categories, "
          f"{size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
