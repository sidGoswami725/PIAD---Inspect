"""Browser-camera source: frames captured by the browser (``getUserMedia``) on the laptop and posted to the backend's
ingest endpoint for the active browser-camera session.

The backend never touches the laptop camera: device choice, permission and preview happen in the browser. The
server validates each posted image, numbers it and queues it (drop_oldest when inspection lags). Capture time for
the deadline is the server's receipt time (the laptop clock is not trusted); the client's own timestamp and sequence
number are stored for reference. Browsers allow camera access only in a secure context (https, or http://localhost
through an SSH tunnel): see docs/ACQUISITION.md.
"""
from __future__ import annotations

import threading
import time

from piad_ec.acquisition.frames import CapturedFrame, inspect_image
from piad_ec.inference.record import utc_now


class BrowserCameraSource:
    kind = "browser_camera"

    def __init__(self, *, queue_policy: str = "drop_oldest", idle_timeout_s: float = 30.0,
                 device_label: str | None = None):
        self.queue_policy = queue_policy
        self.idle_timeout_s = float(idle_timeout_s)
        self.device_label = device_label
        self.seq = 0
        self.frozen_frames = 0
        self.client_skipped = 0
        self.client_state: dict | None = None
        self.last_frame_utc: str | None = None
        self.last_frame_monotonic: float | None = None
        self._last_sha = None
        self._lock = threading.Lock()

    def accept(self, data: bytes, client: dict | None = None) -> CapturedFrame:
        """Validate and number one posted frame. Raises InvalidImage (counted by the session as failed)."""
        t = time.monotonic()
        ext, w, h = inspect_image(data)
        with self._lock:
            self.seq += 1
            seq = self.seq
            f = CapturedFrame(data, ext, w, h, seq, f"browser#{seq}", capture_monotonic=t, client=client or None)
            if f.sha256 == self._last_sha:
                self.frozen_frames += 1
            self._last_sha = f.sha256
            self.last_frame_utc, self.last_frame_monotonic = utc_now(), t
            if client and isinstance(client.get("skipped"), int) and client["skipped"] >= 0:
                self.client_skipped = max(self.client_skipped, client["skipped"])   # cumulative count from the page
        return f

    def idle_s(self, since: float) -> float:
        last = self.last_frame_monotonic if self.last_frame_monotonic is not None else since
        return time.monotonic() - max(last, since)

    def status(self) -> dict:
        return {"device_label": self.device_label, "frames_received": self.seq, "last_frame_utc": self.last_frame_utc,
                "frozen_frames": self.frozen_frames, "client_skipped": self.client_skipped,
                "client_state": self.client_state}
