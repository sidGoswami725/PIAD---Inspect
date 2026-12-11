"""Minimal headless-Chrome driver over the DevTools protocol (stdlib only; no Selenium / Playwright / websockets).

Chrome is started with ``--remote-debugging-pipe``: it reads protocol messages from file descriptor 3 and writes to
file descriptor 4, each message JSON terminated by NUL. Used by the acquisition-page tests and the Phase 6.3 demo to
operate the real page (clicks, form values, screenshots) and to exercise the browser-camera paths:

  * ``fake_camera=True``  Chrome's built-in SYNTHETIC test camera (--use-fake-device-for-media-stream): a generated
                          test pattern, NOT a physical camera;
  * ``fake_camera=False`` no fake device: on a machine without a camera, getUserMedia fails with NotFoundError;
  * ``Browser.setPermission`` (see ``deny_camera``) makes getUserMedia fail with NotAllowedError (permission denied).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

CHROME_CANDIDATES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
WINDOWS = os.name == "nt"


def _windows_browsers() -> list[str]:
    out = []
    for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            out += [os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")]
    return out


def find_chrome() -> str | None:
    """Chrome / Chromium (Linux: on PATH; Windows: the standard install folders, Chrome first, then Edge).
    ``PIAD_CHROME`` overrides."""
    if os.environ.get("PIAD_CHROME") and os.path.isfile(os.environ["PIAD_CHROME"]):
        return os.environ["PIAD_CHROME"]
    for c in CHROME_CANDIDATES + (("chrome", "msedge") if WINDOWS else ()):
        p = shutil.which(c)
        if p:
            return p
    if WINDOWS:
        for p in _windows_browsers():
            if os.path.isfile(p):
                return p
    return None


class _WebSocket:
    """Minimal RFC 6455 client (text frames, ping / close handling) for the DevTools endpoint on Windows, where
    Chrome's --remote-debugging-pipe (file descriptors 3 and 4) is not available."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 10.0):
        import socket
        self.sock = socket.create_connection((host, port), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ChromeError("DevTools WebSocket handshake failed")
            buf += chunk
        head, self.buf = buf.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            raise ChromeError(f"DevTools WebSocket refused: {status!r}")

    def send_text(self, data: bytes) -> None:
        n = len(data)
        hdr = bytearray([0x81])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += n.to_bytes(2, "big")
        else:
            hdr.append(0x80 | 127)
            hdr += n.to_bytes(8, "big")
        mask = os.urandom(4)
        m = (mask * (n // 4 + 1))[:n]
        masked = (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big") if n else b""
        self.sock.sendall(bytes(hdr) + mask + masked)

    def _need(self, n: int, end: float) -> None:
        import socket
        while len(self.buf) < n:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("no DevTools message")
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(1 << 20)
            except socket.timeout:
                raise TimeoutError("no DevTools message") from None
            if not chunk:
                raise ChromeError("Chrome closed the DevTools connection")
            self.buf += chunk

    def recv_text(self, timeout: float) -> bytes:
        end = time.monotonic() + timeout
        parts = []
        while True:
            self._need(2, end)
            b0, b1 = self.buf[0], self.buf[1]
            n, off = b1 & 0x7F, 2
            if n == 126:
                self._need(4, end)
                n, off = int.from_bytes(self.buf[2:4], "big"), 4
            elif n == 127:
                self._need(10, end)
                n, off = int.from_bytes(self.buf[2:10], "big"), 10
            if b1 & 0x80:
                off += 4                                     # servers never mask; tolerated anyway
            self._need(off + n, end)
            payload, self.buf = self.buf[off:off + n], self.buf[off + n:]
            op = b0 & 0x0F
            if op == 0x8:
                raise ChromeError("Chrome closed the DevTools connection")
            if op == 0x9:                                    # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\0\0\0\0" + payload)
                continue
            if op in (0x0, 0x1, 0x2):
                parts.append(payload)
                if b0 & 0x80:
                    return b"".join(parts)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class ChromeError(RuntimeError):
    pass


class HeadlessChrome:
    def __init__(self, *, fake_camera: bool = True, auto_grant: bool = True, window: tuple[int, int] = (1400, 1100),
                 extra_args: tuple[str, ...] = (), chrome: str | None = None):
        exe = chrome or find_chrome()
        if exe is None:
            raise ChromeError("Chrome / Chromium not found")
        self._profile = tempfile.mkdtemp(prefix="piad-chrome-")
        args = [exe, "--headless=new", "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
                f"--user-data-dir={self._profile}", f"--window-size={window[0]},{window[1]}", "--disable-extensions",
                "--disable-background-networking", "--disable-sync", "--mute-audio", *extra_args]
        if fake_camera:
            args.append("--use-fake-device-for-media-stream")
        if auto_grant:
            args.append("--use-fake-ui-for-media-stream")
        self._ws = None
        self._r = self._w = None
        if WINDOWS:                                  # DevTools over a local port (the pipe needs fds 3 / 4)
            args = [a for a in args if a != "--remote-debugging-pipe"] + ["--remote-debugging-port=0",
                                                                         "--remote-debugging-address=127.0.0.1"]
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            port_file = Path(self._profile) / "DevToolsActivePort"
            end = time.monotonic() + 30
            while time.monotonic() < end:
                try:
                    lines = port_file.read_text().split()
                    if len(lines) >= 2:
                        break
                except OSError:
                    pass
                if self.proc.poll() is not None:
                    raise ChromeError("the browser exited at start-up")
                time.sleep(0.1)
            else:
                self.proc.kill()
                raise ChromeError("the browser did not open its DevTools port")
            self._ws = _WebSocket("127.0.0.1", int(lines[0]), lines[1])
        else:
            to_chrome_r, self._w = os.pipe()
            self._r, from_chrome_w = os.pipe()

            def child_fds():
                os.dup2(to_chrome_r, 3)
                os.dup2(from_chrome_w, 4)
            self.proc = subprocess.Popen(args, preexec_fn=child_fds, pass_fds=(3, 4), stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, close_fds=True)
            os.close(to_chrome_r)
            os.close(from_chrome_w)
        self._id = 0
        self._lock = threading.Lock()
        self._buf = b""
        self._pending: dict[int, dict] = {}
        self.events: list[dict] = []
        self.session: str | None = None

    # ------------------------------------------------------------------ protocol
    def _read_message(self, timeout: float) -> dict:
        if self._ws is not None:
            return json.loads(self._ws.recv_text(timeout))
        import select
        end = time.monotonic() + timeout
        while b"\0" not in self._buf:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("no DevTools message")
            r, _, _ = select.select([self._r], [], [], left)
            if r:
                chunk = os.read(self._r, 1 << 20)
                if not chunk:
                    raise ChromeError("Chrome closed the DevTools pipe")
                self._buf += chunk
        msg, self._buf = self._buf.split(b"\0", 1)
        return json.loads(msg)

    def send(self, method: str, params: dict | None = None, session: str | None = "default",
             timeout: float = 30.0) -> dict:
        with self._lock:
            self._id += 1
            mid = self._id
            m = {"id": mid, "method": method, "params": params or {}}
            sid = self.session if session == "default" else session
            if sid:
                m["sessionId"] = sid
            if self._ws is not None:
                self._ws.send_text(json.dumps(m).encode())
            else:
                os.write(self._w, json.dumps(m).encode() + b"\0")
            end = time.monotonic() + timeout
            while True:
                if mid in self._pending:
                    r = self._pending.pop(mid)
                    break
                msg = self._read_message(max(0.01, end - time.monotonic()))
                if "id" in msg:
                    self._pending[msg["id"]] = msg
                else:
                    self.events.append(msg)
        if "error" in r:
            raise ChromeError(f"{method}: {r['error']}")
        return r.get("result", {})

    # ------------------------------------------------------------------ page helpers
    def open(self, url: str, keep_previous: bool = False) -> None:
        """Open ``url`` in a new tab. The previous tab is closed unless ``keep_previous``: every dashboard tab holds a
        live-update (SSE) connection and Chrome allows 6 HTTP/1.1 connections per host, so accumulated tabs stall
        later page loads (found in Phase 6.7)."""
        prev = getattr(self, "target", None)
        if prev and not keep_previous:
            try:
                self.send("Target.closeTarget", {"targetId": prev}, session=None)
            except (ChromeError, TimeoutError):
                pass
        t = self.send("Target.createTarget", {"url": "about:blank"}, session=None)
        self.target = t["targetId"]
        self.session = self.send("Target.attachToTarget", {"targetId": self.target, "flatten": True},
                                 session=None)["sessionId"]
        self.send("Page.enable")
        self.send("Runtime.enable")
        self.send("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'", timeout=20)

    def eval(self, expression: str, timeout: float = 30.0):
        r = self.send("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True,
                                           "userGesture": True}, timeout=timeout)
        if "exceptionDetails" in r:
            raise ChromeError(f"JS error: {r['exceptionDetails'].get('exception', {}).get('description') or r['exceptionDetails']}")
        return r.get("result", {}).get("value")

    def wait_for(self, expression: str, timeout: float = 20.0, poll: float = 0.1):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            try:
                last = self.eval(expression)
                if last:
                    return last
            except ChromeError:
                pass
            time.sleep(poll)
        raise TimeoutError(f"condition not met within {timeout}s: {expression} (last value {last!r})")

    def click(self, element_id: str) -> None:
        self.eval(f"document.getElementById({json.dumps(element_id)}).click()")

    def text(self, element_id: str) -> str:
        return self.eval(f"document.getElementById({json.dumps(element_id)}).textContent")

    def set_value(self, element_id: str, value) -> None:
        self.eval(f"(() => {{ const e = document.getElementById({json.dumps(element_id)}); e.value = {json.dumps(str(value))};"
                  " e.dispatchEvent(new Event('change')); })()")

    def deny_camera(self, origin: str) -> None:
        self.send("Browser.setPermission", {"permission": {"name": "camera"}, "setting": "denied",
                                            "origin": origin}, session=None)

    def screenshot(self, path: str | Path, full_page: bool = True) -> Path:
        params = {"format": "png"}
        if full_page:
            m = self.send("Page.getLayoutMetrics")
            size = m.get("cssContentSize") or m.get("contentSize")
            params.update(captureBeyondViewport=True, clip={"x": 0, "y": 0, "width": size["width"],
                                                            "height": size["height"], "scale": 1})
        data = self.send("Page.captureScreenshot", params)["data"]
        p = Path(path)
        p.write_bytes(base64.b64decode(data))
        return p

    def close(self) -> None:
        try:
            self.send("Browser.close", session=None, timeout=5)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        if self._ws is not None:
            self._ws.close()
        for fd in (self._r, self._w):
            if fd is None:
                continue
            try:
                os.close(fd)
            except OSError:
                pass
        for _ in range(20):                          # Windows: the profile stays locked until the browser has exited
            shutil.rmtree(self._profile, ignore_errors=True)
            if not os.path.exists(self._profile):
                break
            time.sleep(0.25)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
