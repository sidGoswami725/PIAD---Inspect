"""Maintainer tool: pack the installed model weights into the GitHub Release archives and record them.

    python scripts/build_model_release.py [--out dist/models]

Reads industrial-models/MODEL_FILES.sha256, checks every file, writes three uncompressed ZIP archives (each well below
GitHub's 2 GiB limit per release file) and updates industrial-models/release_assets.json with their size and SHA-256.
The archives are reproducible: fixed file order, timestamps and permissions, so the same weights always give the same
SHA-256. Upload the archives to the GitHub Release named in release_assets.json (tag ``models-v1``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from piad_ec import models_dir  # noqa: E402

REPO = "https://github.com/sidGoswami725/PIAD---Inspect"
TAG = "models-v1"
# archive name -> path prefixes (inside industrial-models/) it holds
GROUPS = {
    "piad-models-patchcore-real.zip": ["checkpoints/20261108T080505Z_07_predict/"],
    "piad-models-patchcore-sim.zip": ["checkpoints/20261108T114205Z_07_predict/"],
    "piad-models-efficientad-and-pretrained.zip": ["checkpoints/20261110T132615Z_07_predict/", "pretrained/"],
}
DESCRIPTION = {
    "piad-models-patchcore-real.zip": "PatchCore (cloud model), 14 Real categories",
    "piad-models-patchcore-sim.zip": "PatchCore (cloud model), 16 Sim categories",
    "piad-models-efficientad-and-pretrained.zip": "EfficientAD-S (edge model, 2 categories) and the pretrained "
                                                  "networks (WideResNet-50-2, EfficientAD-S teacher)",
}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "dist" / "models"))
    a = ap.parse_args(argv)
    md = models_dir()
    files = {}
    for line in (md / "MODEL_FILES.sha256").read_text(encoding="utf-8").splitlines():
        if line.strip():
            s, r = line.split(None, 1)
            files[r.strip()] = s
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    assets, used = [], set()
    for name, prefixes in GROUPS.items():
        members = sorted(r for r in files if any(r.startswith(p) for p in prefixes))
        zp = out / name
        with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for r in members:
                p = md / r
                if sha256(p) != files[r]:
                    raise SystemExit(f"{r}: SHA-256 differs from MODEL_FILES.sha256")
                zi = zipfile.ZipInfo(r, date_time=(2026, 11, 14, 0, 0, 0))
                zi.external_attr = 0o444 << 16
                with open(p, "rb") as src, z.open(zi, "w", force_zip64=True) as dst:
                    for b in iter(lambda: src.read(1 << 20), b""):
                        dst.write(b)
        used.update(members)
        size = zp.stat().st_size
        if size >= 2 ** 31:
            raise SystemExit(f"{name}: {size} bytes is over GitHub's 2 GiB limit per release file")
        assets.append({"name": name, "bytes": size, "sha256": sha256(zp), "description": DESCRIPTION[name],
                       "files": members})
        print(f"{name}: {len(members)} files, {size / 1e6:.0f} MB")
    if used != set(files):
        raise SystemExit(f"files not in any archive: {sorted(set(files) - used)}")
    spec = {"_comment": "Model weight archives on the GitHub Release; written by scripts/build_model_release.py, "
                        "read by scripts/download_models.py.",
            "release_tag": TAG, "release_page": f"{REPO}/releases/tag/{TAG}",
            "base_url": f"{REPO}/releases/download/{TAG}", "assets": assets}
    (md / "release_assets.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {md / 'release_assets.json'}; upload the archives in {out} to {spec['release_page']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
