"""Folder image source: deterministic replay of the image files of one folder, chosen inside an allowed root.

The browser never sends filesystem paths: it chooses a configured root by name (e.g. ``demo``) and a relative
sub-folder. ``FolderRoots.resolve`` refuses absolute paths, ``..`` components and anything (including symlinks) that
resolves outside the root. Files are only opened for reading.

Listing: JPG / JPEG / PNG / BMP (case-insensitive); hidden files and other extensions are ignored and COUNTED (the
session reports them). Orders: ``natural`` (default: name with numbers compared numerically, e.g. 2 < 10), ``name``,
``mtime`` (modification time, then name) and ``shuffle`` (seeded: deterministic). The ordered listing is fingerprinted
(``listing_sha256`` over names and sizes) so a replay can be shown to use the same sequence.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from piad_ec.acquisition.frames import IMAGE_EXTENSIONS, CapturedFrame, FrameFailure, InvalidImage, inspect_image

ORDERS = ("natural", "name", "mtime", "shuffle")
_MAX_IGNORED_LISTED = 20


class FolderError(ValueError):
    """Folder selection problem (``code``: unknown_root / invalid_path / outside_root / not_found / not_a_folder /
    empty_folder / too_many_files)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def natural_key(name: str):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.split(r"(\d+)", name) if t != ""]


class FolderRoots:
    def __init__(self, roots: dict[str, str | Path]):
        self.roots = {k: Path(v).resolve() for k, v in roots.items()}

    def names(self) -> list[dict]:
        return [{"root": k, "available": p.is_dir()} for k, p in self.roots.items()]

    def resolve(self, root: str, rel: str = "") -> Path:
        if root not in self.roots:
            raise FolderError("unknown_root", f"unknown folder root {root!r}; allowed: {sorted(self.roots)}")
        base = self.roots[root]
        rel = (rel or "").replace("\\", "/").strip()
        pp = PurePosixPath(rel)
        if rel.startswith("/") or pp.is_absolute() or ".." in pp.parts or "\x00" in rel:
            raise FolderError("invalid_path", "the folder path must be relative to the root, without '..'")
        p = (base / pp).resolve()
        if p != base and base not in p.parents:
            raise FolderError("outside_root", "the folder resolves outside the allowed root")
        if not p.exists():
            raise FolderError("not_found", f"folder {rel or '.'!r} not found in root {root!r}")
        if not p.is_dir():
            raise FolderError("not_a_folder", f"{rel!r} is not a folder")
        return p

    def inside(self, root: str, p: Path) -> bool:
        base = self.roots[root]
        r = p.resolve()
        return r == base or base in r.parents

    def browse(self, root: str, rel: str = "", max_entries: int = 500) -> dict:
        """Sub-folders and image count of one folder (relative names only; nothing outside the root)."""
        p = self.resolve(root, rel)
        subdirs, images, other = [], 0, 0
        with os.scandir(p) as it:
            entries = sorted(it, key=lambda e: natural_key(e.name))
        for e in entries:
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir() and self.inside(root, Path(e.path)):
                    if len(subdirs) < max_entries:
                        subdirs.append(e.name)
                elif e.is_file():
                    if os.path.splitext(e.name)[1].lower() in IMAGE_EXTENSIONS:
                        images += 1
                    else:
                        other += 1
            except OSError:
                other += 1
        rel_norm = PurePosixPath(rel.strip("/")).as_posix() if rel.strip("/") else ""
        parent = None
        if rel_norm:
            parent = PurePosixPath(rel_norm).parent.as_posix()
            parent = "" if parent == "." else parent
        return {"root": root, "path": rel_norm, "parent": parent, "folders": subdirs, "images": images,
                "other_files": other, "truncated": len(subdirs) >= max_entries}


@dataclass(frozen=True)
class Listing:
    files: tuple[tuple[str, int], ...]      # (path relative to the folder, size in bytes), in replay order
    ignored: int
    ignored_examples: tuple[str, ...]
    order: str
    seed: int | None

    @property
    def sha256(self) -> str:
        h = hashlib.sha256()
        for name, size in self.files:
            h.update(f"{name}\t{size}\n".encode())
        return h.hexdigest()

    def summary(self) -> dict:
        return {"files": len(self.files), "ignored_files": self.ignored, "ignored_examples": list(self.ignored_examples),
                "order": self.order, "seed": self.seed, "listing_sha256": self.sha256}


def list_images(folder: Path, *, order: str = "natural", seed: int | None = None, recursive: bool = False,
                max_files: int = 10000, root: Path | None = None) -> Listing:
    if order not in ORDERS:
        raise FolderError("invalid_order", f"order must be one of {ORDERS}")
    root = (root or folder).resolve()
    found: list[tuple[str, int, float]] = []
    ignored, examples = 0, []

    def ignore(name: str):
        nonlocal ignored
        ignored += 1
        if len(examples) < _MAX_IGNORED_LISTED:
            examples.append(name)

    walker = os.walk(folder) if recursive else [(str(folder), [], [e for e in os.listdir(folder)])]
    for dirpath, dirnames, filenames in walker:
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = full.relative_to(folder).as_posix()
            if full.is_dir():
                continue
            if fn.startswith(".") or os.path.splitext(fn)[1].lower() not in IMAGE_EXTENSIONS:
                ignore(rel)
                continue
            r = full.resolve()
            if r != root and root not in r.parents:      # symlink leaving the allowed root
                ignore(rel)
                continue
            try:
                st = full.stat()
            except OSError:                              # dangling link: listed, fails at read time (counted)
                found.append((rel, -1, 0.0))
                continue
            found.append((rel, st.st_size, st.st_mtime))
            if len(found) > max_files:
                raise FolderError("too_many_files", f"more than {max_files} images in the folder")
    if order == "name":
        found.sort(key=lambda x: x[0])
    elif order == "mtime":
        found.sort(key=lambda x: (x[2], natural_key(x[0])))
    else:
        found.sort(key=lambda x: natural_key(x[0]))
        if order == "shuffle":
            random.Random(0 if seed is None else int(seed)).shuffle(found)
    return Listing(tuple((n, s) for n, s, _ in found), ignored, tuple(examples), order,
                   (0 if seed is None else int(seed)) if order == "shuffle" else None)


class FolderSource:
    """Pull source over a fixed listing. ``read()`` returns the next CapturedFrame, a FrameFailure for a file that
    cannot be read or decoded (the session continues), or None when every file has been read."""

    kind = "folder"
    queue_policy = "block"

    def __init__(self, folder: Path, listing: Listing, *, interval_ms: float = 500.0, speed: float = 1.0):
        self.folder, self.listing = folder, listing
        self.interval_s = max(0.0, float(interval_ms)) / 1e3 / float(speed)
        self._i = 0
        self.current: str | None = None

    @property
    def total(self) -> int:
        return len(self.listing.files)

    @property
    def position(self) -> int:
        return self._i

    def open(self) -> None:
        if not self.folder.is_dir():
            raise FolderError("not_found", "the selected folder is no longer available")

    def read(self) -> CapturedFrame | FrameFailure | None:
        if self._i >= len(self.listing.files):
            self.current = None
            return None
        name, _ = self.listing.files[self._i]
        self._i += 1
        seq = self._i                     # frame_seq = position in the listing (1-based): replays map 1:1
        self.current = name
        try:
            with open(self.folder / name, "rb") as fh:
                data = fh.read()
        except OSError as e:
            return FrameFailure(name, "unreadable", f"{type(e).__name__}: {e.strerror or e}")
        try:
            ext, w, h = inspect_image(data)
        except InvalidImage as e:
            return FrameFailure(name, e.reason, str(e))
        return CapturedFrame(data, ext, w, h, seq, name)

    def close(self) -> None:
        self.current = None

    def status(self) -> dict:
        return {"position": self._i, "total": self.total, "current_file": self.current}
