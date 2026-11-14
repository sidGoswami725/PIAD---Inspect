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


def find_chrome() -> str | None:
    for c in CHROME_CANDIDATES:
        p = shutil.which(c)
        if p:
            return p
    return None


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
        for fd in (self._r, self._w):
            try:
                os.close(fd)
            except OSError:
                pass
        shutil.rmtree(self._profile, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
