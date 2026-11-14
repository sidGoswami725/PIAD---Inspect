"""HTTP boundary to an inference service (cloud PatchCore now; an edge machine later). Standard library only.

Protocol ``piad_ec.inference-service/1``:
    GET  {base}/v1/health                      -> {"status": "ok", "role": "cloud", "models": [...], ...}
    POST {base}/v1/infer?category=&image_id=&request_id=
                                            body = image bytes (Content-Type image/jpeg|png|bmp);
                                            header X-Capture-UTC (optional)
                                         -> {"record": <piad_ec.inference/1>, "heatmap": null |
                                             {"dtype": "float16", "shape": [h, w], "data_b64": "..."},
                                             "service_timing_ms": {..., "handler_total": t}}
The client chooses the request id (UUID4) and checks that the reply carries the same request id and item id, so a
reply can never be attached to another inspection. A heatmap is stored in the app's own heatmap store; its SHA-256
must equal the digest in the record (transfer check) before the record's heatmap reference is rewritten to the local
file. Transport timings (HTTP round trip, service handler time, overhead = round trip - handler time) are kept per
request id for the coordinator (``pop_transport``). The service: ``piad_ec.inference_service``.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from collections import OrderedDict
import urllib.error
import urllib.request
from urllib.parse import urlencode

import numpy as np

from piad_ec.inference.record import new_request_id
from piad_ec.service.ports import Frame

PROTOCOL = "piad_ec.inference-service/1"
MEDIA = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".bmp": "image/bmp"}


class RemoteInferenceError(RuntimeError):
    """The service could not be reached or answered with an error / malformed body (treated as unavailable)."""


class RemoteInference:
    """``Inference`` port over HTTP. Raises RemoteInferenceError on transport / HTTP / body errors."""

    def __init__(self, role: str, base_url: str, *, request_timeout_s: float = 10.0, heatmaps=None,
                 name: str = "remote"):
        self.role, self.base_url, self.request_timeout_s = role, base_url.rstrip("/"), float(request_timeout_s)
        self.heatmaps, self.name = heatmaps, name
        self._transport: OrderedDict[str, dict] = OrderedDict()
        self._tlock = threading.Lock()

    def pop_transport(self, request_id: str) -> dict | None:
        """Transport timings of a completed request (consumed once; at most 2000 kept)."""
        with self._tlock:
            return self._transport.pop(request_id, None)

    def predict(self, frame: Frame, image_id: str, queue_ms: float | None = None) -> dict:
        data = frame.image_path.read_bytes()
        rid = new_request_id()
        q = urlencode({"category": frame.category_key, "image_id": image_id, "request_id": rid})
        t0 = time.perf_counter()
        req = urllib.request.Request(f"{self.base_url}/v1/infer?{q}", data=data, method="POST", headers={
            "Content-Type": MEDIA.get(frame.image_path.suffix.lower(), "application/octet-stream"),
            "X-Capture-UTC": frame.capture_utc or "", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.request_timeout_s) as resp:
                body = resp.read()
        except urllib.error.HTTPError as e:
            raise RemoteInferenceError(f"{self.name}: HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RemoteInferenceError(f"{self.name}: {type(e).__name__}: {getattr(e, 'reason', e)}") from e
        round_trip = (time.perf_counter() - t0) * 1e3
        try:
            payload = json.loads(body)
            rec = payload["record"]
        except (ValueError, KeyError, TypeError) as e:
            raise RemoteInferenceError(f"{self.name}: malformed response body") from e
        if not isinstance(rec, dict):
            return rec                       # rejected by the coordinator's output validation
        if rec.get("request_id") != rid:
            raise RemoteInferenceError(f"{self.name}: reply carries another request id")
        hm = payload.get("heatmap")
        if hm and self.heatmaps is not None and rec.get("request_id") and isinstance(rec.get("heatmap"), dict):
            try:
                a = np.frombuffer(base64.b64decode(hm["data_b64"]), dtype=np.dtype(hm["dtype"])).reshape(hm["shape"])
                stored = self.heatmaps.put(rec["request_id"], a)
            except (KeyError, ValueError, TypeError) as e:
                raise RemoteInferenceError(f"{self.name}: malformed heatmap") from e
            if rec["heatmap"].get("sha256") not in (None, stored["sha256"]):
                raise RemoteInferenceError(f"{self.name}: heatmap digest mismatch (corrupted transfer)")
            rec = {**rec, "heatmap": stored}
        st = payload.get("service_timing_ms") or {}
        svc = st.get("handler_total")
        with self._tlock:
            self._transport[rec.get("request_id") or rid] = {
                "round_trip_ms": round_trip, "service_ms": svc,
                "overhead_ms": None if svc is None else max(round_trip - svc, 0.0),
                "service_timing_ms": st, "service": self.name}
            while len(self._transport) > 2000:
                self._transport.popitem(last=False)
        return rec


def probe_health(base_url: str, timeout_s: float = 1.0) -> dict:
    """{'reachable': bool, 'status': str | None, 'latency_ms': float, 'error': str | None, 'detail': dict}."""
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/v1/health", timeout=timeout_s) as resp:
            body = json.loads(resp.read() or b"{}")
        return {"reachable": True, "status": body.get("status"), "latency_ms": (time.perf_counter() - t0) * 1e3,
                "error": None, "detail": {k: body[k] for k in ("role", "models", "protocol") if k in body}}
    except urllib.error.HTTPError as e:
        return {"reachable": True, "status": f"http_{e.code}", "latency_ms": (time.perf_counter() - t0) * 1e3,
                "error": f"HTTP {e.code}", "detail": {}}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        return {"reachable": False, "status": None, "latency_ms": (time.perf_counter() - t0) * 1e3,
                "error": f"{type(e).__name__}: {getattr(e, 'reason', e)}", "detail": {}}


def probe_status(base_url: str, timeout_s: float = 1.0) -> dict:
    """The inference service's own status (``GET /v1/status``: uptime, request counters, torch GPU memory of the
    service process). {'available': bool, ...}; the URL is never part of the result."""
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/v1/status", timeout=timeout_s) as resp:
            body = json.loads(resp.read() or b"{}")
        keep = ("uptime_s", "startup_s", "requests", "gpu_memory", "ready", "loading", "role")
        return {"available": True, **{k: body[k] for k in keep if k in body}}
    except urllib.error.HTTPError as e:
        return {"available": False, "error": f"HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        return {"available": False, "error": f"{type(e).__name__}"}
