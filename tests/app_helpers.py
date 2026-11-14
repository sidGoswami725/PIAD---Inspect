"""Helpers for the Phase 6 backend tests: test configurations, synthetic images, an ASGI driver and a stub inference
service speaking ``piad_ec.inference-service/1`` over real HTTP."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import yaml
from PIL import Image

from piad_ec import PROJECT_ROOT
from piad_ec.inference.record import make_record, new_request_id, utc_now
from piad_ec.inference_service.models import InMemoryHeatmaps

DEFAULT = yaml.safe_load((PROJECT_ROOT / "configs" / "app" / "default.yaml").read_text())
PARTS = "Sim/CL/Parts"


def write_config(tmp_path: Path, *, edge="mock", cloud="mock", cloud_url="http://127.0.0.1:9", max_upload_mb=5.0,
                 categories=(PARTS,), instance="test", **pipeline) -> Path:
    c = json.loads(json.dumps(DEFAULT))
    c["storage"] = {"data_dir": str(tmp_path / "data"), "instance": instance, "thumbnail_px": 64}
    c["logging"] = {"level": "INFO", "json": True, "to_file": False}
    # real edge model: cuda, or PIAD_EDGE_DEVICE (cpu on the Windows CPU deployment)
    c["edge"] = {"backend": edge, "device": "cpu" if edge == "mock" else (os.environ.get("PIAD_EDGE_DEVICE") or "cuda"),
                 "timeout_ms": None}
    c["cloud"].update(backend=cloud, url=cloud_url, request_timeout_s=5, health_timeout_s=0.5, health_cache_s=0)
    c["server"]["max_upload_mb"] = max_upload_mb
    c["pipeline"].update(pipeline)
    c["categories"] = {k: v for k, v in c["categories"].items() if k in categories}
    c["testing"] = {"allow_mock_inference": "mock" in (edge, cloud)}
    p = tmp_path / f"app_{instance}.yaml"
    p.write_text(yaml.safe_dump(c))
    return p


def grey_png(level: int, size: int = 48, fmt: str = "PNG") -> bytes:
    """Uniform grey image; the mock edge score is level / 255 (Parts demo thresholds: <= 0.137 accept,
    > 0.256 reject, in between uncertain)."""
    b = io.BytesIO()
    Image.new("RGB", (size, size), (level, level, level)).save(b, fmt)
    return b.getvalue()


ACCEPT_IMG, UNCERTAIN_IMG, REJECT_IMG = grey_png(20), grey_png(50), grey_png(128)


def call(app, method: str, path: str, query: str = "", body: bytes = b"", headers=()):
    """Drive the ASGI app (no server, no HTTP client dependency). Returns (status, headers dict, body bytes)."""
    msgs = []
    hdrs = [(k.lower().encode(), v.encode()) for k, v in headers]
    if body:
        hdrs.append((b"content-length", str(len(body)).encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query.encode(), "headers": hdrs,
             "client": ("test", 1), "server": ("test", 80), "root_path": ""}
    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)

    async def send(m):
        msgs.append(m)
    asyncio.run(app(scope, receive, send))
    start = next(m for m in msgs if m["type"] == "http.response.start")
    data = b"".join(m.get("body", b"") for m in msgs if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, data


def jcall(app, method, path, query="", body=b"", headers=()):
    s, h, b = call(app, method, path, query, body, headers)
    return s, json.loads(b)


class StubInferenceService:
    """Real HTTP server implementing the inference-service protocol with a configurable behaviour:
    mode 'ok' (score = scale * mean grey level, heatmap included), 'http500', 'garbage', 'wrong_item',
    'other_request_id', 'bad_digest'; ``delay_s`` sleeps before answering."""

    def __init__(self, scale: float = 6.0, mode: str = "ok", delay_s: float = 0.0):
        self.scale, self.mode, self.delay_s, self.calls = scale, mode, delay_s, 0
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None, raw=None):
                data = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/v1/health":
                    self._send(200, {"status": "ok", "role": "cloud", "protocol": "piad_ec.inference-service/1",
                                     "models": ["stub"]})
                else:
                    self._send(404, {"error": "no route"})

            def do_POST(self):
                import time
                stub.calls += 1
                n = int(self.headers.get("Content-Length", 0))
                data = self.rfile.read(n)
                q = parse_qs(urlparse(self.path).query)
                if stub.delay_s:
                    time.sleep(stub.delay_s)
                if stub.mode == "http500":
                    return self._send(500, {"error": "boom"})
                if stub.mode == "garbage":
                    return self._send(200, raw=b"not json")
                with Image.open(io.BytesIO(data)) as im:
                    g = float(np.asarray(im.convert("L"), dtype=float).mean() / 255.0)
                rid = q.get("request_id", [new_request_id()])[0] if stub.mode != "other_request_id" else new_request_id()
                h = "c" * 64
                a = (np.ones((16, 16)) * g).astype(np.float16)
                hm = InMemoryHeatmaps("cloud").put(rid, a)
                if stub.mode == "bad_digest":
                    hm["sha256"] = "0" * 64
                rec = make_record(image_id=q["image_id"][0] if stub.mode != "wrong_item" else "other", role="cloud",
                                  model={"name": "patchcore-stub", "version": "stub-v0", "checkpoint_sha256": h,
                                         "config_sha256": h},
                                  category_key=q["category"][0], device="stub", received_utc=utc_now(),
                                  status="ok", score=stub.scale * g, request_id=rid, heatmap=hm,
                                  timing_ms={"inference": 1.0, "total": 1.0})
                self._send(200, {"record": rec, "heatmap": {"dtype": "float16", "shape": [16, 16],
                                                            "data_b64": base64.b64encode(a.tobytes()).decode()},
                                 "service_timing_ms": {"handler_total": 1.5}})

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request, client_address):  # client gave up (timeout tests): not an error here
                pass

        self.server = Quiet(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------------------------------- servers
def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Served:
    """Run an ASGI app with Uvicorn in a background thread on a free loopback port (real HTTP)."""

    def __init__(self, app, port: int | None = None):
        import uvicorn

        from piad_ec.app.server import AppServer
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        cfg = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_config=None, access_log=False, lifespan="on",
                             timeout_graceful_shutdown=5)
        self.server = AppServer(cfg) if hasattr(app, "state") else uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        import time
        import urllib.error
        import urllib.request
        self.thread.start()
        for _ in range(600):
            try:
                urllib.request.urlopen(f"{self.url}/", timeout=1)
                return self
            except urllib.error.HTTPError:      # any HTTP answer means the server is up
                return self
            except Exception:  # noqa: BLE001
                if not self.thread.is_alive():
                    raise RuntimeError("server thread died")
                time.sleep(0.05)
        raise TimeoutError("server did not start")

    def stop(self):
        if hasattr(self.server, "request_exit"):
            self.server.request_exit()           # also ends live-update streams at once
        else:
            self.server.should_exit = True
        self.thread.join(timeout=15)

    def __exit__(self, *a):
        self.stop()


class FakeAdapter:
    """Stand-in for a PatchCore adapter in automated tests: score = scale * mean grey level of the decoded image,
    anomaly map = constant grey level (so a mixed-up reply is detectable); optional delay and failure."""
    name = "fake-patchcore"
    device = "cpu"

    def __init__(self, scale=6.0, delay_s=0.0, fail=False):
        self.scale, self.delay_s, self.fail = scale, delay_s, fail

    def config(self):
        return {"fake": True, "scale": self.scale}

    def timed_single(self, path):
        import time
        from piad_ec.predict.interface import ImagePrediction
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail:
            raise RuntimeError("simulated CUDA failure")
        with Image.open(path) as im:
            g = float(np.asarray(im.convert("L"), dtype=float).mean() / 255.0)
        ms = {"decode": 0.1, "preprocess": 0.1, "inference": 0.5, "postprocess": 0.1, "total": 0.8}
        return ImagePrediction(Path(path), self.scale * g, np.full((16, 16), g, dtype=np.float32)), ms


def fake_pool(categories=(PARTS,), broken=(), failing_load=(), scale=6.0, delay_s=0.0):
    """ModelPool over fake adapters (no GPU); ``failing_load`` categories fail at start-up, ``broken`` fail per
    request."""
    from piad_ec.inference_service.models import ModelPool
    reg = {"models": {"fake/serve": {"files": [{"category_key": c} for c in (*categories, *broken, *failing_load)]}}}
    adapters = {}

    def loader(rid, ck, registry):
        if ck in failing_load:
            raise FileNotFoundError("checkpoint missing")
        adapters[ck] = FakeAdapter(scale, delay_s, fail=ck in broken)
        return adapters[ck], {"checkpoint_sha256": "a" * 64, "entry_sha256": "b" * 64, "memory_bank_rows": 10,
                              "search": "fake"}
    pool = ModelPool("cloud", [("fake/serve", c) for c in (*categories, *broken, *failing_load)], reg,
                     loader=loader, self_check=False)
    pool.adapters = adapters
    return pool


# ---------------------------------------------------------------------------------------------------- acquisition
class FakeCaptureBackend:
    """Scripted stand-in for a camera (``CaptureBackend``): grey frames of ``level`` (+ a frame counter pixel unless
    ``frozen``), optional per-read delay, read failures at given read numbers, open errors and failing reopens."""
    name = "fake-capture"

    def __init__(self, level: int = 50, size: int = 48, open_error: str | None = None, fail_reads=(),
                 failing_reopens: int = 0, frozen: bool = False, delay_s: float = 0.0):
        self.level, self.size, self.open_error, self.fail_reads = level, size, open_error, set(fail_reads)
        self.failing_reopens, self.frozen, self.delay_s = failing_reopens, frozen, delay_s
        self.opens = self.reads = self.releases = 0
        self.is_open = False

    def open(self, device, *, width=None, height=None, fps=None):
        from piad_ec.acquisition.camera import CameraError
        self.opens += 1
        if self.open_error:
            raise CameraError(self.open_error, f"simulated {self.open_error}")
        if self.opens > 1 and self.failing_reopens > 0:
            self.failing_reopens -= 1
            raise CameraError("not_found", "simulated: device gone")
        self.is_open = True
        return {"width": self.size, "height": self.size, "fps": 30.0, "backend": "fake"}

    def read(self, flush=0):
        import time
        from piad_ec.acquisition.camera import CameraError
        if self.delay_s:
            time.sleep(self.delay_s)
        self.reads += 1
        if self.reads in self.fail_reads or not self.is_open:
            self.is_open = False
            raise CameraError("disconnected", "simulated disconnect")
        a = np.full((self.size, self.size, 3), self.level, dtype=np.uint8)
        if not self.frozen:
            a[0, 0, 0] = self.reads % 256
        return a

    def encode(self, frame, encoding, jpeg_quality):
        b = io.BytesIO()
        Image.fromarray(frame[:, :, ::-1]).save(b, "PNG")
        return b.getvalue()

    def release(self):
        self.releases += 1
        self.is_open = False


def make_images(folder: Path, levels, prefix: str = "img_", fmt: str = "PNG", ext: str = "png") -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i, lvl in enumerate(levels):
        p = folder / f"{prefix}{i}.{ext}"
        p.write_bytes(grey_png(int(lvl), fmt=fmt))
        out.append(p)
    return out


def wait_until(fn, timeout: float = 10.0, poll: float = 0.02):
    import time
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(poll)
    raise TimeoutError("condition not met")
