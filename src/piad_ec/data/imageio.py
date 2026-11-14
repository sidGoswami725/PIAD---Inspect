"""Read-only image helpers. Files are opened for reading only; nothing is ever written back."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
from PIL import Image


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def pixel_sha256(arr: np.ndarray) -> str:
    """Hash of decoded pixels + shape: identical for byte-different encodings of the same image."""
    h = hashlib.sha256()
    h.update(str(arr.shape).encode())
    h.update(np.ascontiguousarray(arr).tobytes())
    return h.hexdigest()


def load_rgb(path: str | Path) -> np.ndarray:
    """Decode to HxWx3 uint8 RGB. RGBA alpha is dropped (audit verifies alpha is fully opaque)."""
    with Image.open(path) as im:
        im.load()
        return np.asarray(im.convert("RGB"))


def image_info(path: str | Path) -> dict:
    out = {"readable": False, "error": "", "width": None, "height": None, "mode": "",
           "alpha_min": None, "pixel_sha256": ""}
    try:
        with Image.open(path) as im:
            im.verify()  # structural check
        with Image.open(path) as im:
            im.load()     # full decode
            out.update(width=im.size[0], height=im.size[1], mode=im.mode)
            if im.mode in ("RGBA", "LA", "PA"):
                out["alpha_min"] = int(np.asarray(im.getchannel("A")).min())
            rgb = np.asarray(im.convert("RGB"))
        out["pixel_sha256"] = pixel_sha256(rgb)
        out["readable"] = True
    except Exception as e:  # noqa: BLE001 - record any decode failure
        out["error"] = repr(e)
    return out


def mask_info(path: str | Path, threshold: int = 127) -> dict:
    out = {"mask_readable": False, "mask_error": "", "mask_width": None, "mask_height": None,
           "mask_mode": "", "mask_n_unique": None, "mask_fg_fraction": None}
    try:
        with Image.open(path) as im:
            im.load()
            out.update(mask_width=im.size[0], mask_height=im.size[1], mask_mode=im.mode)
            a = np.asarray(im.convert("L"))
        out["mask_n_unique"] = int(np.unique(a).size)
        out["mask_fg_fraction"] = float((a > threshold).mean())
        out["mask_readable"] = True
    except Exception as e:  # noqa: BLE001
        out["mask_error"] = repr(e)
    return out


def thumbnail(path: str | Path, size: int) -> np.ndarray:
    """Flattened size x size RGB uint8 vector. Pillow's BILINEAR resize is antialiased when downscaling."""
    with Image.open(path) as im:
        t = im.convert("RGB").resize((size, size), Image.Resampling.BILINEAR)
        return np.asarray(t, dtype=np.uint8).reshape(-1)
