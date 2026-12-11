"""Install and verify the model weights in industrial-models/ (Windows and Linux; Python standard library only).

    python scripts/install_models.py --from D    # copy the weights from D: the industrial-models folder downloaded from
                                                 # Google Drive, a folder containing it, or a folder holding the .zip
                                                 # file(s) Google Drive produced for it (no need to extract them)
    python scripts/install_models.py             # the files were already put into industrial-models/: verify them
    python scripts/install_models.py --verify    # only check the installed files; change nothing

The weights (34 files, about 3.1 GB: 30 PatchCore checkpoints, 2 EfficientAD-S checkpoints, 2 pretrained networks) are
too large for the Git repository; they are distributed separately as a complete copy of the industrial-models folder
(see industrial-models/README.md). The files are found by their path inside that folder (checkpoints/..., pretrained/...),
wherever they are below D, so it does not matter how the download was extracted (one folder or several, or not at all).
Every file is checked against industrial-models/MODEL_FILES.sha256 before it is installed, and the trained checkpoints
are made read-only (the model registry refuses writable checkpoint files). Files already installed and correct are left
alone, so the command can be repeated.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from piad_ec import models_dir  # noqa: E402

MODELS = models_dir()
MANIFEST = MODELS / "MODEL_FILES.sha256"
INCOMING = MODELS / "_incoming"
CHUNK = 1 << 20
HOW = ("Download the 'industrial-models' folder from the project's Google Drive link (README.md, 'Running on another "
       "PC'), then run: python scripts/install_models.py --from <download folder>  (Windows: "
       "scripts\\install_windows.ps1 -ModelsFrom <download folder>)")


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


def _matches(path: str, rel: str) -> bool:
    path = path.replace("\\", "/")
    return path == rel or path.endswith("/" + rel)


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


def install_from(src: Path, missing: dict[str, str], cache: dict) -> int:
    """Copy every missing file found below ``src`` (as a plain file or inside a .zip) whose SHA-256 is right."""
    own = MODELS.resolve()
    plain: dict[str, list[Path]] = {r: [] for r in missing}
    zips: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(src):
        d = Path(dirpath)
        if d.resolve() == own or own in d.resolve().parents:
            dirnames[:] = []                          # never copy the installation onto itself
            continue
        for name in filenames:
            f = d / name
            rel_here = f.relative_to(src).as_posix()
            if name.lower().endswith(".zip"):
                zips.append(f)
            for r in missing:
                if _matches(rel_here, r):
                    plain[r].append(f)
    done = 0
    for r, sha in list(missing.items()):
        for f in plain[r]:
            if sha256(f) == sha:
                place(f, r, move=False)
                cache.pop(r, None)
                del missing[r]
                done += 1
                print(f"  installed {r}")
                break
            print(f"  skipped {f} (SHA-256 differs from MODEL_FILES.sha256)")
    for z in sorted(zips):
        if not missing:
            break
        try:
            zf = zipfile.ZipFile(z)
        except zipfile.BadZipFile:
            print(f"  skipped {z} (not a readable .zip; was the download complete?)")
            continue
        with zf:
            for info in zf.infolist():
                hit = next((r for r in missing if not info.is_dir() and _matches(info.filename, r)), None)
                if hit is None:
                    continue
                INCOMING.mkdir(parents=True, exist_ok=True)
                tmp = INCOMING / PurePosixPath(hit).name
                with zf.open(info) as s, open(tmp, "wb") as d:
                    shutil.copyfileobj(s, d, CHUNK)
                if sha256(tmp) == missing[hit]:
                    place(tmp, hit, move=True)
                    cache.pop(hit, None)
                    del missing[hit]
                    done += 1
                    print(f"  installed {hit} (from {z.name})")
                else:
                    tmp.unlink()
                    print(f"  skipped {info.filename} in {z.name} (SHA-256 differs from MODEL_FILES.sha256)")
    shutil.rmtree(INCOMING, ignore_errors=True)
    return done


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
        print(f"FAILED: {len(bad)} model file problem(s). {HOW}")
        return 1
    print(f"OK: all {len(files)} model files in {MODELS} are present and verified; checkpoints are read-only.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", help="folder with the downloaded industrial-models folder or its .zip file(s)")
    ap.add_argument("--verify", action="store_true", help="only verify the installed files")
    a = ap.parse_args(argv)

    files = manifest()
    cache: dict[str, bool] = {}
    if a.verify:
        return finish(files, cache, True)
    missing = {r: s for r, s in files.items() if not installed_ok(r, s, cache)}
    if not missing:
        print(f"all {len(files)} model files are already installed with the right SHA-256")
        return finish(files, cache, False)
    print(f"{len(missing)} of {len(files)} model files missing or different")
    if not a.src:
        print(HOW)
        return 1
    src = Path(a.src).expanduser().resolve()
    if not src.is_dir():
        print(f"FAILED: {src} is not a folder. {HOW}")
        return 1
    print(f"looking for the model files in {src} ...")
    n = install_from(src, missing, cache)
    print(f"installed {n} file(s)")
    return finish(files, cache, False)


if __name__ == "__main__":
    sys.exit(main())
