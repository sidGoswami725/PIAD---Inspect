"""GPU metrics for the system page, only from sources that can be read reliably; otherwise ``available: false``.

  nvidia-smi   device name, total / used memory, utilisation, temperature, and this process's own memory
               (``--query-compute-apps``); absent driver tool -> unavailable
  torch        the allocator figures of THIS process (allocated / reserved), only if torch is already imported and
               CUDA is initialised (never initialised just to report)
Nothing is estimated.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time

_cache: dict = {}
_lock = threading.Lock()


def _smi(args: list[str], timeout: float) -> list[list[str]]:
    out = subprocess.run(["nvidia-smi", *args, "--format=csv,noheader,nounits"], capture_output=True, text=True,
                         timeout=timeout, check=True).stdout
    return [[x.strip() for x in line.split(",")] for line in out.strip().splitlines() if line.strip()]


def _num(v: str):
    try:
        return float(v)
    except ValueError:
        return None          # e.g. "[N/A]"


def snapshot(max_age_s: float = 5.0, timeout_s: float = 2.0) -> dict:
    with _lock:
        if _cache and time.monotonic() - _cache["t"] < max_age_s:
            return _cache["v"]
    v = {"devices": None, "process": None, "torch": None}
    if shutil.which("nvidia-smi"):
        try:
            rows = _smi(["--query-gpu=index,name,memory.total,memory.used,utilization.gpu,temperature.gpu"],
                        timeout_s)
            v["devices"] = {"available": True, "source": "nvidia-smi", "gpus": [
                {"index": int(r[0]), "name": r[1], "memory_total_mib": _num(r[2]), "memory_used_mib": _num(r[3]),
                 "utilization_pct": _num(r[4]), "temperature_c": _num(r[5])} for r in rows]}
            apps = _smi(["--query-compute-apps=pid,used_memory"], timeout_s)
            mine = [r for r in apps if r and r[0] == str(os.getpid())]
            v["process"] = {"available": True, "source": "nvidia-smi", "pid": os.getpid(),
                            "memory_used_mib": _num(mine[0][1]) if mine else 0.0, "compute_processes": len(apps)}
        except (subprocess.SubprocessError, OSError, ValueError, IndexError) as e:
            v["devices"] = {"available": False, "source": "nvidia-smi", "error": type(e).__name__}
    else:
        v["devices"] = {"available": False, "source": "nvidia-smi", "error": "nvidia-smi not found"}
    torch = sys.modules.get("torch")
    try:
        if torch is not None and torch.cuda.is_available() and torch.cuda.is_initialized():
            v["torch"] = {"available": True, "source": "torch allocator (this process)",
                          "allocated_mib": torch.cuda.memory_allocated() / 2**20,
                          "reserved_mib": torch.cuda.memory_reserved() / 2**20}
        else:
            v["torch"] = {"available": False, "source": "torch allocator (this process)",
                          "error": "CUDA not initialised in this process"}
    except Exception as e:  # noqa: BLE001
        v["torch"] = {"available": False, "source": "torch allocator (this process)", "error": type(e).__name__}
    with _lock:
        _cache.update(t=time.monotonic(), v=v)
    return v
