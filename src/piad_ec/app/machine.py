"""Facts about the inspection station's computer (no host name, user name, address or path): processor, cores,
memory, operating system and Python. Used by the assistant ("machine information") and the system page."""
from __future__ import annotations

import functools
import os
import platform
import sys


def _memory() -> dict:
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                            ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                            ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                            ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                            ("ullAvailExtendedVirtual", ctypes.c_uint64)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m))
            return {"total_gb": round(m.ullTotalPhys / 2**30, 1), "available_gb": round(m.ullAvailPhys / 2**30, 1)}
        info = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, v = line.split(":", 1)
                info[k] = int(v.split()[0]) * 1024
        return {"total_gb": round(info["MemTotal"] / 2**30, 1), "available_gb": round(info["MemAvailable"] / 2**30, 1)}
    except Exception:  # noqa: BLE001
        return {"total_gb": None, "available_gb": None}


@functools.lru_cache(maxsize=1)
def _cpu_name() -> str:
    try:
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return " ".join(str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).split())
        with open("/proc/cpuinfo") as fh:
            for line in fh:
                if line.startswith("model name"):
                    return " ".join(line.split(":", 1)[1].split())
    except Exception:  # noqa: BLE001
        pass
    return platform.processor() or "unknown"


def host_info() -> dict:
    mem = _memory()
    return {"processor": _cpu_name(), "logical_cores": os.cpu_count(), "memory_total_gb": mem["total_gb"],
            "memory_available_gb": mem["available_gb"],
            "operating_system": f"{platform.system()} {platform.release()} ({platform.version()})",
            "python": sys.version.split()[0], "architecture": platform.machine()}
