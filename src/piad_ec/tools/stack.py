"""Helpers for demonstration scripts that start the real stack (cloud inference service + backend) as processes and
talk to it over HTTP (stdlib only)."""
from __future__ import annotations

import json
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from piad_ec import PROJECT_ROOT


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(method: str, url: str, body: dict | None = None, data: bytes | None = None, timeout: float = 60.0,
         content_type: str | None = None):
    """(status, decoded JSON or None)."""
    headers = {}
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else None
        except ValueError:
            return e.code, None


def wait_until(url: str, ok, timeout_s: float, proc) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited ({proc.returncode}) while waiting for {url}")
        try:
            s, b = http("GET", url, timeout=2)
            if ok(s, b):
                return time.monotonic() - t0
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.5)
    raise TimeoutError(url)


def start(cmd: list[str], env: dict, log: Path):
    fh = open(log, "w")
    return subprocess.Popen(cmd, cwd=PROJECT_ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT,
                            start_new_session=True), fh


def stop(proc, fh, timeout: float = 60.0) -> int:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if not fh.closed:
        fh.close()
    return proc.returncode


def gpu_by_pid() -> dict:
    out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                         capture_output=True, text=True).stdout
    res = {}
    for line in out.strip().splitlines():
        pid, mem = [x.strip() for x in line.split(",")]
        res[int(pid)] = float(mem)
    return res


def rss_mb(pid: int) -> float | None:
    """Resident set size of a process (Linux /proc), MiB. The run scripts start a shell wrapper that execs Python,
    so the PID is the Python process itself."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None
