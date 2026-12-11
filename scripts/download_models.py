"""Download, verify and install the model weights into industrial-models/ (Windows and Linux; Python standard library only).

    python scripts/download_models.py                 # download the archives listed in industrial-models/release_assets.json
    python scripts/download_models.py --from-dir D    # use archives already downloaded into folder D (no internet)
    python scripts/download_models.py --bundle D      # copy from a folder with the industrial-models layout
                                                      # (D/checkpoints/..., D/pretrained/...), e.g. another installation
    python scripts/download_models.py --verify        # only check the installed files; change nothing

The weights (34 files, about 3.1 GB: 30 PatchCore checkpoints, 2 EfficientAD-S checkpoints, 2 pretrained networks) are
too large for the Git repository; they are published as archives on the project's GitHub Release (release_assets.json
gives the URL, the size and the SHA-256 of each archive). Every archive is checked against its SHA-256 before it is
opened, every installed file against industrial-models/MODEL_FILES.sha256, and the trained checkpoints are made
read-only (the model registry refuses writable checkpoint files). Files already installed and correct are left alone,
so the command can be repeated; an interrupted download resumes. The download source can be changed with --base-url or
the PIAD_MODELS_BASE_URL environment variable (a mirror, or a local web server for testing).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from piad_ec import models_dir  # noqa: E402

MODELS = models_dir()
MANIFEST = MODELS / "MODEL_FILES.sha256"
ASSETS = MODELS / "release_assets.json"
DOWNLOADS = MODELS / "_downloads"
CHUNK = 1 << 20


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def manifest() -> dict[str, str]:
    out = {}
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if line.strip():
            sha, rel = line.split(None, 1)
            out[rel.strip()] = sha.lower()
    return out


def target(rel: str) -> Path:
    p = PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"unsafe path in the manifest: {rel}")
    return MODELS.joinpath(*p.parts)


def installed_ok(rel: str, sha: str, cache: dict) -> bool:
    if rel not in cache:
        t = target(rel)
        cache[rel] = t.is_file() and sha256(t) == sha
    return cache[rel]


def place(src: Path, rel: str, *, move: bool) -> None:
    dst = target(rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():                                  # a wrong copy from an earlier attempt
        os.chmod(dst, stat.S_IWRITE | stat.S_IREAD)
        dst.unlink()
    if move:
        shutil.move(str(src), str(dst))
    else:
        shutil.copyfile(src, dst)


def fetch(url: str, dst: Path, size: int) -> None:
    """Download with resume (HTTP Range) and a progress line."""
    part = dst.with_name(dst.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if have < size:
        req = urllib.request.Request(url, headers={"User-Agent": "piad-inspect-model-download"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        with urllib.request.urlopen(req, timeout=60) as r:
            if have and r.status != 206:              # server ignored the range: start again
                have = 0
            t0, last = time.monotonic(), 0.0
            with open(part, "ab" if have else "wb") as fh:
                while True:
                    b = r.read(CHUNK)
                    if not b:
                        break
                    fh.write(b)
                    have += len(b)
                    now = time.monotonic()
                    if now - last > 2 or have >= size:
                        rate = have / max(now - t0, 1e-6) / 1e6
                        print(f"\r  {have / 1e6:8.0f} / {size / 1e6:.0f} MB  ({rate:.1f} MB/s)", end="", flush=True)
                        last = now
            print()
    part.replace(dst)


def install_archive(asset: dict, zpath: Path, files: dict[str, str]) -> int:
    got = sha256(zpath)
    if got != asset["sha256"]:
        raise SystemExit(f"FAILED: {zpath.name}: SHA-256 {got} differs from {asset['sha256']} (corrupt or wrong file; "
                         f"delete it and run again)")
    staging = DOWNLOADS / (zpath.stem + ".extract")
    shutil.rmtree(staging, ignore_errors=True)
    n = 0
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = info.filename
            if rel not in files:
                raise SystemExit(f"FAILED: {zpath.name} contains {rel}, which is not in MODEL_FILES.sha256")
            out = staging.joinpath(*PurePosixPath(rel).parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)
            if sha256(out) != files[rel]:
                raise SystemExit(f"FAILED: {rel} from {zpath.name}: SHA-256 differs from MODEL_FILES.sha256")
            place(out, rel, move=True)
            n += 1
    shutil.rmtree(staging, ignore_errors=True)
    return n


def finish(files: dict[str, str], cache: dict, verify_only: bool) -> int:
    bad = []
    for rel, sha in files.items():
        t = target(rel)
        if not installed_ok(rel, sha, cache):
            bad.append(("missing" if not t.is_file() else "SHA-256 differs") + f": {rel}")
            continue
        if rel.startswith("checkpoints/") and os.access(t, os.W_OK):
            if verify_only:
                bad.append(f"writable (must be read-only): {rel}")
            else:
                os.chmod(t, stat.S_IREAD | (t.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH)))
    for b in bad:
        print("FAIL", b)
    if bad:
        print(f"FAILED: {len(bad)} model file problem(s); run: python scripts/download_models.py")
        return 1
    print(f"OK: all {len(files)} model files in {MODELS} are present and verified; checkpoints are read-only.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default=os.environ.get("PIAD_MODELS_BASE_URL", ""),
                    help="download from here instead of the GitHub Release URL in release_assets.json")
    ap.add_argument("--from-dir", help="folder that already contains the archives (no download)")
    ap.add_argument("--bundle", help="folder with the industrial-models layout to copy the files from")
    ap.add_argument("--keep-downloads", action="store_true", help="keep the archives in industrial-models/_downloads")
    ap.add_argument("--verify", action="store_true", help="only verify the installed files")
    a = ap.parse_args(argv)

    files = manifest()
    cache: dict[str, bool] = {}
    if a.verify:
        return finish(files, cache, True)
    missing = [r for r, s in files.items() if not installed_ok(r, s, cache)]
    if not missing:
        print(f"all {len(files)} model files are already installed with the right SHA-256; nothing to download")
        return finish(files, cache, False)
    print(f"{len(missing)} of {len(files)} model files missing or different")

    if a.bundle:
        src = Path(a.bundle).resolve()
        n = 0
        for rel in missing:
            f = src.joinpath(*PurePosixPath(rel).parts)
            if not f.is_file():
                print("MISSING in bundle:", rel)
                continue
            place(f, rel, move=False)
            cache.pop(rel, None)
            n += 1
        print(f"copied {n} files from {src}")
        return finish(files, cache, False)

    spec = json.loads(ASSETS.read_text(encoding="utf-8"))
    base = (a.base_url or spec["base_url"]).rstrip("/")
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    for asset in spec["assets"]:
        need = [r for r in asset["files"] if r in missing]
        if not need:
            print(f"{asset['name']}: all {len(asset['files'])} files already installed")
            continue
        if a.from_dir:
            zpath = Path(a.from_dir).resolve() / asset["name"]
            if not zpath.is_file():
                raise SystemExit(f"FAILED: {zpath} not found")
        else:
            zpath = DOWNLOADS / asset["name"]
            if not (zpath.is_file() and zpath.stat().st_size == asset["bytes"]):
                print(f"downloading {asset['name']} ({asset['bytes'] / 1e6:.0f} MB) from {base}/")
                try:
                    fetch(f"{base}/{asset['name']}", zpath, asset["bytes"])
                except (urllib.error.URLError, OSError) as e:
                    raise SystemExit(f"FAILED to download {asset['name']}: {e}. Check the internet connection and run the "
                                     f"command again (it resumes). If the file is not on {spec['release_page']}, get the "
                                     f"archives another way and use --from-dir <folder> or --bundle <folder>.") from None
        print(f"verifying and installing {asset['name']} ...")
        n = install_archive(asset, zpath, files)
        for r in asset["files"]:
            cache.pop(r, None)
        print(f"  {n} files installed")
        if not a.from_dir and not a.keep_downloads:
            zpath.unlink()
    if DOWNLOADS.is_dir() and not any(DOWNLOADS.iterdir()):
        DOWNLOADS.rmdir()
    return finish(files, cache, False)


if __name__ == "__main__":
    sys.exit(main())
