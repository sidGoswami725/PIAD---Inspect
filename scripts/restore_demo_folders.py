#!/usr/bin/env python
"""Rebuild the folder-replay demo folders (data/demo/) from YOUR copy of the PIAD dataset.

The demo images are copies of PIAD test images. The PIAD licence is unclear, so the images are not included in this
release; only their manifests are (data/demo/*.manifest.csv: file name, source path in the dataset, SHA-256). This
script copies each listed image from the dataset and writes the deliberately broken test files of parts-faults-v1
again, then checks every file against the SHA-256 in the manifest. The dataset is only read.

Usage:  .venv/bin/python scripts/restore_demo_folders.py        (dataset location: docs/MODEL_SETUP.md)
"""
from __future__ import annotations

import csv
import hashlib
import io
import shutil
import sys

from PIL import Image

from piad_ec import PROJECT_ROOT
from piad_ec.config import dataset_root, load_yaml

DEMO = PROJECT_ROOT / "data" / "demo"


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def gif_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (90, 90, 90)).save(buf, "GIF")
    return buf.getvalue()


def main() -> int:
    try:
        root = dataset_root(load_yaml("configs/dataset/piad.yaml"))
    except FileNotFoundError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    bad = []
    for man in sorted(DEMO.glob("*.manifest.csv")):
        folder = DEMO / man.name.removesuffix(".manifest.csv")
        rows = list(csv.DictReader(open(man, newline="")))
        tmp = folder.with_name(folder.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        first_valid = next((r["source_rel_path"] for r in rows if r.get("source_rel_path")), None)
        for r in rows:
            kind = r.get("kind", "valid")
            if r.get("source_rel_path"):
                src = root / r["source_rel_path"]
                if not src.is_file():
                    bad.append(f"{folder.name}/{r['file']}: dataset file missing: {r['source_rel_path']}")
                    continue
                data = src.read_bytes()
            elif kind == "broken:truncated_png":
                sample = (root / first_valid).read_bytes()
                data = sample[: len(sample) // 3]
            elif kind == "broken:empty_file":
                data = b""
            elif kind == "broken:text_as_jpg":
                data = b"this is not an image\n"
            elif kind == "broken:gif_as_png":
                data = gif_bytes()
            elif kind == "ignored_extension":
                data = b"ignored by folder replay\n" if r["file"].endswith(".txt") else gif_bytes()
            else:
                bad.append(f"{folder.name}/{r['file']}: unknown kind {kind}")
                continue
            if sha(data) != r["sha256"]:
                bad.append(f"{folder.name}/{r['file']}: SHA-256 differs from the manifest")
            (tmp / r["file"]).write_bytes(data)
        if any(b.startswith(folder.name + "/") for b in bad):
            shutil.rmtree(tmp)
            continue
        shutil.rmtree(folder, ignore_errors=True)
        tmp.rename(folder)
        print(f"OK  {folder.relative_to(PROJECT_ROOT)}: {len(rows)} files, all SHA-256 verified")
    for b in bad:
        print(f"FAIL {b}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
