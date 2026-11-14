"""Device-camera source: frames from a camera attached to the machine that runs acquisition (OpenCV / V4L2).

The capture backend is replaceable (``CaptureBackend``): ``OpenCVBackend`` is the default; tests inject fakes. A
Logitech (UVC) webcam needs no special code: it is selected by device index or ``/dev/videoN`` in the session
configuration (or ``acquisition.device_camera.device`` / ``PIAD_CAMERA_DEVICE``). Inference and decisions are not
touched by the choice of camera.

Failure handling (codes reported to the session and the API):
  not_found          the device node does not exist
  permission_denied  the node exists but this user may not open it (Linux: add the user to the 'video' group)
  open_failed        the device could not be opened or gave no first frame (busy, or not a capture node)
  disconnected       a frame read failed during capture -> reconnect with backoff, then 'failed' after N attempts
The workstation in this project has no camera: only the not_found path has been exercised against real OpenCV. The
capture, reconnect and frozen-feed paths are tested with an injected fake backend.
"""
from __future__ import annotations

import glob
import hashlib
import os
import re
import sys
import threading
import time
from typing import Protocol

from piad_ec.acquisition.frames import CapturedFrame

_DEV_RE = re.compile(r"^/dev/video\d{1,3}$")
ENCODINGS = ("jpg", "png")


class CameraError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SourceFailed(RuntimeError):
    """The source cannot deliver frames any more (the session ends as 'failed')."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def parse_device(device) -> int | str:
    """Device index (int, or digits) or a ``/dev/videoN`` path. Anything else is refused (no arbitrary paths)."""
    if isinstance(device, bool):
        raise ValueError("invalid camera device")
    if isinstance(device, int):
        if not 0 <= device < 1000:
            raise ValueError("camera index out of range")
        return device
    s = str(device).strip()
    if s.isdigit():
        return parse_device(int(s))
    if _DEV_RE.match(s):
        return s
    raise ValueError("camera device must be an index (0, 1, ...) or /dev/videoN")


def device_path(device: int | str) -> str:
    return f"/dev/video{device}" if isinstance(device, int) else device


def list_devices() -> dict:
    """Video devices of THIS machine (the backend), without opening them (opening could disturb a running
    capture). Linux: /dev/video* with the kernel's device name and access rights."""
    if not sys.platform.startswith("linux"):
        return {"platform": sys.platform, "devices": [],
                "note": "device enumeration is implemented for Linux (V4L2); use a device index on this platform"}
    out = []
    for p in sorted(glob.glob("/dev/video*"), key=lambda x: int(re.sub(r"\D", "", x) or 0)):
        if not _DEV_RE.match(p):
            continue
        n = p.removeprefix("/dev/video")
        name = None
        try:
            with open(f"/sys/class/video4linux/video{n}/name") as fh:
                name = fh.read().strip()
        except OSError:
            pass
        out.append({"device": p, "index": int(n), "name": name, "accessible": os.access(p, os.R_OK | os.W_OK),
                    "note": "some nodes are metadata-only; the first node of a UVC camera is normally the capture "
                            "node"})
    return {"platform": "linux", "devices": out,
            "note": None if out else "no video devices on the backend machine (/dev/video* absent)"}


class CaptureBackend(Protocol):
    name: str

    def open(self, device: int | str, *, width: int | None, height: int | None, fps: float | None) -> dict:
        """Open the device; return the actual properties. Raises CameraError."""

    def read(self, flush: int = 0):
        """Next frame as an HxWx3 BGR uint8 array (``flush``: stale buffered frames to discard first). Raises
        CameraError('disconnected')."""

    def encode(self, frame, encoding: str, jpeg_quality: int) -> bytes:
        """Encoded image bytes."""

    def release(self) -> None:
        ...


class OpenCVBackend:
    name = "opencv"

    def __init__(self):
        self._cap = None

    def open(self, device, *, width=None, height=None, fps=None) -> dict:
        import cv2
        linux = sys.platform.startswith("linux")
        if linux:
            path = device_path(device)
            if not os.path.exists(path):
                raise CameraError("not_found", f"camera {path} not found on the backend machine")
            if not os.access(path, os.R_OK | os.W_OK):
                raise CameraError("permission_denied", f"no permission to open {path} (Linux: add the user running "
                                                       "the backend to the 'video' group)")
        cap = cv2.VideoCapture(device if isinstance(device, int) else device,
                               cv2.CAP_V4L2 if linux else cv2.CAP_ANY)
        if not cap.isOpened():
            cap.release()
            raise CameraError("open_failed", f"camera {device} could not be opened (busy, or not a capture device)")
        for prop, v in ((cv2.CAP_PROP_FRAME_WIDTH, width), (cv2.CAP_PROP_FRAME_HEIGHT, height),
                        (cv2.CAP_PROP_FPS, fps)):
            if v:
                cap.set(prop, float(v))
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            raise CameraError("open_failed", f"camera {device} opened but delivered no frame")
        self._cap = cap
        return {"width": int(frame.shape[1]), "height": int(frame.shape[0]),
                "fps": float(cap.get(cv2.CAP_PROP_FPS) or 0) or None, "backend": cap.getBackendName()}

    def read(self, flush: int = 0):
        if self._cap is None:
            raise CameraError("disconnected", "camera not open")
        for _ in range(max(0, flush)):
            self._cap.grab()
        ok, frame = self._cap.read()
        if not ok or frame is None:
            raise CameraError("disconnected", "frame read failed (camera disconnected?)")
        return frame

    def encode(self, frame, encoding: str, jpeg_quality: int) -> bytes:
        import cv2
        params = [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_quality)] if encoding == "jpg" else []
        ok, buf = cv2.imencode(f".{encoding}", frame, params)
        if not ok:
            raise CameraError("encode_failed", "frame encoding failed")
        return buf.tobytes()

    def release(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class DeviceCameraSource:
    """Pull source. Frames are captured every ``interval_ms`` (the camera's own rate is higher; stale buffered frames
    are flushed). Queue policy drop_oldest: when inspection lags, old frames are dropped and counted, capture never
    waits for inference."""

    kind = "device_camera"

    def __init__(self, device, *, backend: CaptureBackend | None = None, interval_ms: float = 1000.0,
                 width: int | None = None, height: int | None = None, fps: float | None = None,
                 encoding: str = "jpg", jpeg_quality: int = 95, reconnect_attempts: int = 5,
                 reconnect_backoff_ms: float = 500.0, flush_frames: int = 2, queue_policy: str = "drop_oldest"):
        if encoding not in ENCODINGS:
            raise ValueError(f"encoding must be one of {ENCODINGS}")
        self.device = parse_device(device)
        self.backend = backend or OpenCVBackend()
        self.interval_s = max(0.0, float(interval_ms)) / 1e3
        self.width, self.height, self.fps = width, height, fps
        self.encoding, self.jpeg_quality = encoding, int(jpeg_quality)
        self.reconnect_attempts, self.reconnect_backoff_s = int(reconnect_attempts), float(reconnect_backoff_ms) / 1e3
        self.flush_frames = int(flush_frames)
        self.queue_policy = queue_policy
        self.state = "closed"
        self.props: dict = {}
        self.seq = 0
        self.reconnects = 0
        self.frozen_frames = 0
        self.last_error: dict | None = None
        self._last_sha = None
        self._lock = threading.Lock()

    @property
    def label(self) -> str:
        return device_path(self.device)

    def open(self) -> None:
        self.state = "opening"
        try:
            self.props = self.backend.open(self.device, width=self.width, height=self.height, fps=self.fps)
        except CameraError as e:
            self.state = "failed"
            self.last_error = {"code": e.code, "message": str(e)}
            raise
        self.state = "capturing"

    def on_resume(self) -> None:
        """After a pause the driver buffer holds stale frames: the next read flushes them (``flush_frames``)."""

    def _reconnect(self, abort: threading.Event | None) -> None:
        self.state = "reconnecting"
        for attempt in range(1, self.reconnect_attempts + 1):
            wait = self.reconnect_backoff_s * attempt
            if abort is not None and abort.wait(wait):
                raise SourceFailed("stopped", "stopped while reconnecting")
            if abort is None:
                time.sleep(wait)
            try:
                self.backend.release()
                self.props = self.backend.open(self.device, width=self.width, height=self.height, fps=self.fps)
                self.reconnects += 1
                self.state = "capturing"
                return
            except CameraError as e:
                self.last_error = {"code": e.code, "message": str(e), "attempt": attempt}
        self.state = "failed"
        raise SourceFailed("disconnected", f"camera {self.label} disconnected; {self.reconnect_attempts} reconnect "
                                           "attempts failed")

    def read(self, abort: threading.Event | None = None) -> CapturedFrame:
        while True:
            try:
                img = self.backend.read(flush=self.flush_frames if self.interval_s >= 0.1 else 0)
                break
            except CameraError as e:
                self.last_error = {"code": e.code, "message": str(e)}
                self._reconnect(abort)
        t_mono, data = time.monotonic(), self.backend.encode(img, self.encoding, self.jpeg_quality)
        sha = hashlib.sha256(data).hexdigest()
        with self._lock:
            self.seq += 1
            if sha == self._last_sha:
                self.frozen_frames += 1        # identical to the previous frame: possible frozen feed
            self._last_sha = sha
            seq = self.seq
        return CapturedFrame(data, self.encoding, int(img.shape[1]), int(img.shape[0]), seq,
                             f"{self.label}#{seq}", capture_monotonic=t_mono, sha256=sha)

    def close(self) -> None:
        try:
            self.backend.release()
        finally:
            if self.state != "failed":
                self.state = "closed"

    def status(self) -> dict:
        return {"device": self.label, "backend": getattr(self.backend, "name", type(self.backend).__name__),
                "state": self.state, "properties": self.props, "frames": self.seq, "reconnects": self.reconnects,
                "frozen_frames": self.frozen_frames, "last_error": self.last_error}
