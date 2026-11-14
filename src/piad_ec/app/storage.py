"""Managed file storage for inspection images, thumbnails and heatmaps (no blobs in the database).

Layout under ``<data_dir>/<instance>/``:
    images/YYYY-MM-DD/<upload_id>.<ext>    original image bytes as received (jpg / png / bmp)
    thumbs/YYYY-MM-DD/<upload_id>.jpg      thumbnail (longest side ``thumbnail_px``)
    heatmaps/<request_id>.npy              float16 anomaly maps (``HeatmapStore``; one per prediction)
    renders/<request_id>_<mode>.png        rendered heatmap PNGs (cache, regenerable)
    inspections.sqlite                     the inspection database
    logs/app.jsonl                         structured logs
The DB stores references relative to the instance root and SHA-256 digests. ``resolve`` refuses any reference that
leaves the root (no path traversal).
"""
from __future__ import annotations

import hashlib
import io
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

import numpy as np
from PIL import Image

# One image-validation implementation for uploads, acquisition sources and the inference service:
from piad_ec.acquisition.frames import FORMATS, MAX_PIXELS, InvalidImage, inspect_image  # noqa: F401
from piad_ec.inference.predictor import HeatmapStore

MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "bmp": "image/bmp"}


class FileStore:
    def __init__(self, root: str | Path, thumbnail_px: int = 160):
        self.root = Path(root).resolve()
        self.thumbnail_px = int(thumbnail_px)
        for d in ("images", "thumbs", "heatmaps", "renders", "logs"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.heatmaps = HeatmapStore(self.root / "heatmaps")
        self._lock = threading.Lock()

    @property
    def db_path(self) -> Path:
        return self.root / "inspections.sqlite"

    @property
    def log_file(self) -> Path:
        return self.root / "logs" / "app.jsonl"

    def rel(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root).as_posix()

    def resolve(self, ref: str) -> Path:
        p = (self.root / ref).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError("reference outside the storage root")
        return p

    def ref_from_uri(self, uri: str | None) -> str | None:
        """Storage reference for a ``file://`` heatmap URI inside this store; None otherwise."""
        if not uri:
            return None
        u = urlparse(uri)
        if u.scheme != "file":
            return None
        try:
            # url2pathname: '/C:/x/y.npy' -> 'C:\x\y.npy' on Windows; on POSIX it is unquote (unchanged behaviour)
            return self.rel(Path(url2pathname(u.path)))
        except ValueError:
            return None

    def put_image(self, data: bytes, ext: str) -> dict:
        """Store original bytes and a thumbnail. Returns refs, digest and the absolute image path (server side)."""
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        uid = uuid.uuid4().hex
        img = self.root / "images" / day / f"{uid}.{ext}"
        th = self.root / "thumbs" / day / f"{uid}.jpg"
        img.parent.mkdir(parents=True, exist_ok=True)
        th.parent.mkdir(parents=True, exist_ok=True)
        img.write_bytes(data)
        with Image.open(io.BytesIO(data)) as im:
            t = im.convert("RGB")
            t.thumbnail((self.thumbnail_px, self.thumbnail_px))
            t.save(th, "JPEG", quality=85)
        return {"image_ref": self.rel(img), "thumb_ref": self.rel(th), "image_sha256": hashlib.sha256(data).hexdigest(),
                "path": img}

    def discard(self, *refs: str | None) -> None:
        for r in refs:
            if r:
                try:
                    self.resolve(r).unlink(missing_ok=True)
                except ValueError:
                    pass

    def render_heatmap(self, heatmap_ref: str, image_ref: str | None = None, overlay: bool = False) -> Path:
        """PNG of a stored heatmap (viridis, scaled to its own min-max), optionally blended over the image. Cached."""
        src = self.resolve(heatmap_ref)
        mode = "overlay" if (overlay and image_ref) else "map"
        out = self.root / "renders" / f"{src.stem}_{mode}.png"
        if out.exists():
            return out
        from matplotlib import colormaps
        a = np.load(src, allow_pickle=False).astype(np.float32)
        lo, hi = float(np.nanmin(a)), float(np.nanmax(a))
        n = (a - lo) / (hi - lo) if hi > lo else np.zeros_like(a)
        rgb = (colormaps["viridis"](n)[..., :3] * 255).astype(np.uint8)
        im = Image.fromarray(rgb)
        if mode == "overlay":
            with Image.open(self.resolve(image_ref)) as base:
                b = base.convert("RGB").resize(im.size, Image.BILINEAR)
            im = Image.blend(b, im, 0.45)
        with self._lock:
            tmp = out.with_suffix(".tmp.png")
            im.save(tmp, "PNG")
            tmp.replace(out)
        return out

    def check_writable(self) -> None:
        p = self.root / f".write_check_{uuid.uuid4().hex}"
        p.write_bytes(b"ok")
        p.unlink()
