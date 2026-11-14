"""Fault-injecting HTTP proxy for tests and fault demonstrations (Phase 6.7). NOT part of the inspection pipeline.

Placed between the backend and the cloud inference service (``PIAD_CLOUD_URL`` points at the proxy), it forwards every
request unchanged, optionally after an injected delay, or fails it:
  mode "pass"     forward (after ``delay_s``, applied to /v1/infer only unless ``delay_all``)
  mode "drop"     close the connection without a reply (cloud unreachable)
  mode "http500"  answer 500 (cloud service error)
The real service and models are untouched; every injected fault is labelled as injected by the scripts using it.
"""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FaultProxy:
    def __init__(self, target: str, delay_s: float = 0.0, mode: str = "pass", delay_all: bool = False):
        self.target, self.delay_s, self.mode, self.delay_all = target.rstrip("/"), delay_s, mode, delay_all
        self.forwarded = self.dropped = self.failed = 0
        proxy = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _handle(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else None
                if proxy.mode == "drop":
                    proxy.dropped += 1
                    self.close_connection = True
                    try:
                        self.connection.shutdown(2)
                    except OSError:
                        pass
                    return
                if proxy.mode == "http500":
                    proxy.failed += 1
                    data = b'{"error": {"code": "injected_fault", "message": "fault proxy: injected HTTP 500"}}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if proxy.delay_s and (proxy.delay_all or self.path.startswith("/v1/infer")):
                    time.sleep(proxy.delay_s)
                req = urllib.request.Request(proxy.target + self.path, data=body, method=method,
                                             headers={k: v for k, v in self.headers.items() if k.lower() in ("content-type", "accept")})
                try:
                    with urllib.request.urlopen(req, timeout=60) as r:
                        status, data, ctype = r.status, r.read(), r.headers.get("Content-Type", "application/json")
                except urllib.error.HTTPError as e:
                    status, data, ctype = e.code, e.read(), e.headers.get("Content-Type", "application/json")
                except (urllib.error.URLError, OSError):
                    proxy.failed += 1
                    self.close_connection = True
                    return
                proxy.forwarded += 1
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:                    # the client gave up (timeout): expected with injected delays
                    pass

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self.server = Quiet(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._t = threading.Thread(target=self.server.serve_forever, name="fault-proxy", daemon=True)

    def set(self, *, delay_s: float | None = None, mode: str | None = None) -> None:
        if delay_s is not None:
            self.delay_s = float(delay_s)
        if mode is not None:
            if mode not in ("pass", "drop", "http500"):
                raise ValueError("mode must be pass, drop or http500")
            self.mode = mode

    def start(self) -> "FaultProxy":
        self._t.start()
        return self

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *a):
        self.close()
