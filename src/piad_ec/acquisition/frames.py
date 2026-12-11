"""Captured frames and frame-level failures shared by every image source."""
from __future__ import annotations

import hashlib
import io
import time
from dataclasses import dataclass, field

from PIL import Image, UnidentifiedImageError

from piad_ec.inference.record import utc_now

FORMATS = {"JPEG": "jpg", "PNG": "png", "BMP": "bmp"}
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp")
MAX_PIXELS = 50_000_000


class InvalidImage(ValueError):
    """The bytes are not a decodable JPEG / PNG / BMP image (``reason``: empty / unsupported_format / corrupt /
    too_large)."""

    def __init__(self, message: str, reason: str = "corrupt"):
        super().__init__(message)
        self.reason = reason


def inspect_image(data: bytes) -> tuple[str, int, int]:
    """(extension, width, height) of an image, or InvalidImage. Decodes fully, so truncated files are refused."""
    if not data:
        raise InvalidImage("empty file", "empty")
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            if fmt not in FORMATS:
                raise InvalidImage(f"unsupported image format {fmt}; use JPEG, PNG or BMP", "unsupported_format")
            if im.width * im.height > MAX_PIXELS:
                raise InvalidImage(f"image too large ({im.width}x{im.height})", "too_large")
            im.load()
            return FORMATS[fmt], im.width, im.height
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError, ValueError) as e:
        if isinstance(e, InvalidImage):
            raise
        raise InvalidImage(f"not a decodable image: {type(e).__name__}", "corrupt") from e


@dataclass
class CapturedFrame:
    """One acquired image, as encoded bytes, with its capture metadata.

    ``seq`` is the per-session sequence number (1, 2, ...); the inspection's ``item_ref`` is ``<session_id>:<seq>``.
    ``capture_monotonic`` anchors the decision deadline (queue wait is charged against it)."""
    data: bytes
    ext: str
    width: int
    height: int
    seq: int
    name: str                      # folder: path relative to the selected folder; camera: device + frame counter
    capture_utc: str = field(default_factory=utc_now)
    capture_monotonic: float = field(default_factory=time.monotonic)
    sha256: str = ""
    client: dict | None = None     # browser camera: client-reported capture time / sequence (not trusted for timing)
    enqueued_monotonic: float | None = None
    category_key: str | None = None  # per-image category (folder sessions with category "auto"); None: the session's

    def __post_init__(self):
        if not self.sha256:
            self.sha256 = hashlib.sha256(self.data).hexdigest()

    @property
    def nbytes(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class FrameFailure:
    """A frame that could not be acquired (counted and listed in the session; never silently skipped)."""
    name: str
    reason: str        # unreadable / empty / corrupt / unsupported_format / too_large / read_error
    message: str
    utc: str = field(default_factory=utc_now)
