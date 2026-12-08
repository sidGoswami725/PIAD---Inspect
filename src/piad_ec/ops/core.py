"""Operator operations: check, reset (archive), up, down, status, validate-session.

Safety rules
  * ``reset`` never deletes: it MOVES ``data/app/<instance>/`` to ``data/app/_archive/<instance>-<UTC time>/`` after the
    operator types the instance name. It refuses run instances (names that start with a run id), names outside
    ``[a-z][a-z0-9_-]*``, paths that resolve outside ``data/app/``, and instances whose stack is running. Datasets,
    checkpoints, predictions, runs and reports are never touched.
  * ``up`` starts the cloud PatchCore service, waits for its readiness endpoint (all configured categories loaded and
    self-checked), then starts the backend and waits for ``/api/v1/health/ready`` = ready. It never sleeps blindly: it
    polls the real endpoints and stops waiting as soon as a process exits.
  * ``down`` stops the backend first with SIGTERM (it drains the active acquisition session: frames already acquired
    are inspected; one decision and one actuator command per inspection) and only then the cloud service.
"""
from __future__ import annotations

import csv
import hashlib
import importlib.metadata as md
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from piad_ec import PROJECT_ROOT



def shown(p: Path) -> str:
    """A path as printed to the operator's terminal (often visible in recordings): relative to the project folder."""
    try:
        return Path(p).resolve().relative_to(PROJECT_ROOT).as_posix()   # same text on Linux and Windows
    except ValueError:
        return Path(p).name


def app_data() -> Path:
    """Instance root: data/app (or PIAD_APP_DATA_DIR, as for the backend)."""
    v = os.environ.get("PIAD_APP_DATA_DIR")
    p = Path(v) if v else PROJECT_ROOT / "data" / "app"
    return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()


_INSTANCE = re.compile(r"^[a-z][a-z0-9_-]{0,40}$")
LOCKS = (("requirements.lock.txt", True), ("requirements-models.lock.txt", True), ("requirements-service.lock.txt", True),
         ("requirements-assistant.lock.txt", False), ("requirements-llm.lock.txt", False))

# ---------------------------------------------------------------------------------------------------- Windows
# Native Windows 11, CPU-only deployment (docs/WINDOWS_SETUP.md; wrappers scripts/*_windows.ps1). On Linux nothing in
# this section is used: the Linux code paths below are unchanged.
WINDOWS = sys.platform == "win32"
if WINDOWS:
    # Windows lock files (CPU PyTorch, Windows wheel hashes). The assistant's Anthropic SDK is optional (a warning when
    # missing); the local Qwen lock file is hash-pinned to Linux wheels and is not part of the Windows deployment.
    LOCKS = (("requirements.lock.txt", True), ("requirements-windows-models.lock.txt", True),
             ("requirements-windows-service.lock.txt", True), ("requirements-windows-assistant.lock.txt", False))
# services started by ``up`` / ``cloud-start``: Linux run script and the Python module it executes (same arguments)
_SERVICES = {"cloud": ("run_cloud_service.sh", "piad_ec.inference_service"), "backend": ("run_app.sh", "piad_ec.app"),
             "llm": ("run_llm_server.sh", "piad_ec.llm_server")}
_WIN_STILL_ACTIVE = 259
_WIN_CREATE_NEW_CONSOLE, _WIN_CREATE_NEW_PROCESS_GROUP = 0x00000010, 0x00000200
_WIN_CREATE_BREAKAWAY_FROM_JOB, _WIN_CREATE_NO_WINDOW = 0x01000000, 0x08000000


def _win_alive(pid: int) -> bool:
    """Windows process liveness without touching the process (``os.kill(pid, 0)`` would TERMINATE it on Windows)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5                  # ERROR_ACCESS_DENIED: exists (another user's process)
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _WIN_STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _spawn(service: str, args: list[str], env: dict, log_path: Path) -> subprocess.Popen:
    """Start a service in the background, output appended to ``log_path``.
    Linux: its run script in a new session (unchanged). Windows: the same Python module with this interpreter (the
    project's .venv) in its own hidden console and process group, so ``_term`` can stop it gracefully with Ctrl+Break,
    and detached from the starting terminal (it keeps running after ``up`` returns)."""
    script, module = _SERVICES[service]
    if not WINDOWS:
        return subprocess.Popen([str(PROJECT_ROOT / "scripts" / script), *args], cwd=PROJECT_ROOT, env=env,
                                stdout=open(log_path, "a"), stderr=subprocess.STDOUT, start_new_session=True)
    env = {**env, "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1", **({"TRANSFORMERS_OFFLINE": "1"} if service == "llm" else {})}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0                                       # SW_HIDE: no console window on the desktop
    flags = _WIN_CREATE_NEW_CONSOLE | _WIN_CREATE_NEW_PROCESS_GROUP
    log = open(log_path, "a", encoding="utf-8")
    cmd = [sys.executable, "-m", module, *args]
    try:                                                     # leave the terminal's job object if it allows that
        return subprocess.Popen(cmd, cwd=PROJECT_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=flags | _WIN_CREATE_BREAKAWAY_FROM_JOB, startupinfo=si)
    except OSError:
        return subprocess.Popen(cmd, cwd=PROJECT_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=flags, startupinfo=si)


def _win_ctrl_break(pid: int) -> bool:
    """Send Ctrl+Break to the process group ``pid`` (a service started by ``_spawn``) = graceful stop: Uvicorn handles
    SIGBREAK like SIGTERM on Linux (the backend drains the active session first). A short helper process attaches to
    the service's console, so this works from any terminal and never signals the caller's own console."""
    code = ("import ctypes, sys; k = ctypes.WinDLL('kernel32'); pid = int(sys.argv[1]); k.FreeConsole(); "
            "ok = k.AttachConsole(pid) and k.SetConsoleCtrlHandler(None, True) and k.GenerateConsoleCtrlEvent(1, pid); "
            "sys.exit(0 if ok else 1)")
    r = subprocess.run([sys.executable, "-c", code, str(pid)], creationflags=_WIN_CREATE_NO_WINDOW, timeout=30,
                       capture_output=True)
    return r.returncode == 0


def _win_terminate(pid: int) -> None:
    """Forced stop of the process TREE (Windows has no SIGKILL). Only after a graceful stop timed out. A tree kill is
    needed because a venv's python.exe on Windows is a launcher that runs the interpreter as a child process."""
    try:
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=30,
                       creationflags=_WIN_CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        try:
            os.kill(pid, signal.SIGTERM)                     # on Windows: TerminateProcess of this process only
        except OSError:
            pass


CPU_STACK_RAM_GB = 5.0     # free RAM recommended before 'up' with CPU inference (measured stack: docs/WINDOWS_SETUP.md)


def _configured_devices(cfg, cloud_config: str) -> tuple[str, str]:
    """Effective torch devices (edge, cloud): the configuration files, overridden by PIAD_EDGE_DEVICE /
    PIAD_INFER_DEVICE as the services themselves do."""
    edge = os.environ.get("PIAD_EDGE_DEVICE") or (getattr(getattr(cfg, "edge", None), "device", None) or "cuda")
    try:
        from piad_ec.inference_service.__main__ import load_service_config
        cloud = load_service_config(cloud_config).get("device") or "cuda"   # applies PIAD_INFER_DEVICE
    except Exception:  # noqa: BLE001 - reported by the cloud configuration check
        cloud = os.environ.get("PIAD_INFER_DEVICE") or "cuda"
    return str(edge), str(cloud)


def _venv_python() -> str:
    return r".venv\Scripts\python.exe" if WINDOWS else ".venv/bin/python"


_WIN_TEXT = (("scripts/download_pretrained.sh or scripts/import_models.sh BUNDLE_FOLDER", r"scripts\import_models_windows.ps1"),
             ("scripts/import_models.sh BUNDLE_FOLDER", r"scripts\import_models_windows.ps1"),
             ("scripts/demo.sh", r"scripts\demo_windows.ps1"),
             (".venv/bin/pip install", r".venv\Scripts\python.exe -m pip install"),
             (".venv/bin/python scripts/", r".venv\Scripts\python.exe scripts\\"),
             ("ssh -N -L", "(not needed on this PC) ssh -N -L"))


def for_platform(text: str) -> str:
    """Operator-facing text with the Windows commands on Windows (the Linux text is unchanged elsewhere)."""
    if not WINDOWS or not isinstance(text, str):
        return text
    for a, b in _WIN_TEXT:
        text = text.replace(a, b)
    return text


def _memory_available_gb() -> float | None:
    """Available physical memory (GB). Windows: GlobalMemoryStatusEx; Linux: MemAvailable."""
    try:
        if WINDOWS:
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
            return m.ullAvailPhys / 1e9
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024 / 1e9
    except Exception:  # noqa: BLE001
        return None
    return None


class OpsError(RuntimeError):
    """An operation was refused or failed; ``fix`` tells the operator what to do."""

    def __init__(self, message: str, fix: str = ""):
        super().__init__(message)
        self.message, self.fix = message, fix


# ---------------------------------------------------------------------------------------------------- helpers
def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def http_json(url: str, timeout: float = 3.0, method: str = "GET") -> tuple[int, dict | None]:
    req = urllib.request.Request(url, method=method, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, None


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    if WINDOWS:
        return _win_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:                                                   # zombie = exited child not yet reaped
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


def instance_dir(instance: str) -> Path:
    if not _INSTANCE.match(instance or ""):
        raise OpsError(f"invalid instance name {instance!r}", "use lowercase letters, digits, '-' or '_' (e.g. demo)")
    p = (app_data() / instance).resolve()
    if p.parent != app_data():
        raise OpsError("the instance resolves outside data/app/")
    return p


def pidfile(instance: str) -> Path:
    return instance_dir(instance) / "run" / "stack.json"


# ---------------------------------------------------------------------------------------------------- check
def check(*, app_config: str = "configs/app/default.yaml", cloud_config: str = "configs/inference_service/cloud.yaml",
          app_port: int = 8000, cloud_port: int = 8001, verify_checkpoints: bool = True) -> list[dict]:
    """Environment, configuration, data and model checks. Each result: name, status ok/warn/fail, detail, fix."""
    out: list[dict] = []

    def add(name, status, detail, fix=""):
        out.append({"name": name, "status": status, "detail": detail, "fix": fix})
    add("python", "ok" if sys.version_info[:2] == (3, 10) else "warn", sys.version.split()[0],
        "the project was built and tested with Python 3.10 (.venv)")
    for lock, required in LOCKS:
        path = PROJECT_ROOT / lock
        if not path.exists():
            add(f"lock {lock}", "fail" if required else "warn", "missing")
            continue
        bad, n = [], 0
        for line in path.read_text().splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", line.strip())
            if not m:
                continue
            n += 1
            try:
                have = md.version(m.group(1))
            except md.PackageNotFoundError:
                have = None
            if have != m.group(2):
                bad.append(f"{m.group(1)} {have or 'missing'} != {m.group(2)}")
        status = "ok" if not bad else ("fail" if required else "warn")
        fix = (f".venv/bin/pip install --require-hashes --no-deps -r {lock}" if "--hash=sha256:" in path.read_text()
               else f".venv/bin/pip install --no-deps -r {lock}")
        if WINDOWS:
            fix = "powershell -ExecutionPolicy Bypass -File scripts\\install_windows.ps1 (docs/WINDOWS_SETUP.md)"
        add(f"lock {lock}", status, f"{n} pinned packages" + (f"; {len(bad)} differ: {bad[:3]}" if bad else " installed"),
            fix if bad else "")
    r = subprocess.run([sys.executable, "-m", "pip", "check"], capture_output=True, text=True)
    add("pip check", "ok" if r.returncode == 0 else "fail", (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr) else "",
        "reinstall from the lock files" if r.returncode else "")
    try:
        from piad_ec.app.config import load_config
        cfg = load_config(app_config, env={})
        add("app configuration", "ok", f"{app_config}: categories {', '.join(c.category_key for c in cfg.categories)}")
    except Exception as e:  # noqa: BLE001
        cfg = None
        add("app configuration", "fail", f"{type(e).__name__}: {e}", f"fix {app_config}")
    try:
        from piad_ec.inference_service.__main__ import load_service_config, wanted_models
        scfg = load_service_config(cloud_config)
        from piad_ec.model_registry import load_registry as _lr
        add("cloud service configuration", "ok", f"{cloud_config}: {len(wanted_models(scfg, _lr()))} categories")
    except Exception as e:  # noqa: BLE001
        add("cloud service configuration", "fail", f"{type(e).__name__}: {e}", f"fix {cloud_config}")
    if cfg is not None:
        try:
            from piad_ec.model_registry import load_registry, verify_entry
            reg = load_registry()
            ids = sorted({c.edge_model for c in cfg.categories} | {c.cloud_model for c in cfg.categories})
            probs = {i: verify_entry(i, reg, check_files=verify_checkpoints) for i in ids}
            bad = {k: v for k, v in probs.items() if v}
            add("model registry and checkpoints", "ok" if not bad else "fail",
                f"{len(ids)} registered models" + (" (SHA-256 verified)" if verify_checkpoints else " (hashes not checked: --quick)")
                + (f"; problems: {bad}" if bad else ""),
                "install the model files: scripts/import_models.sh BUNDLE_FOLDER (docs/MODEL_SETUP.md)" if bad else "")
        except Exception as e:  # noqa: BLE001
            add("model registry and checkpoints", "fail", f"{type(e).__name__}: {e}")
        try:                                               # release: the pretrained networks the models are built on
            from piad_ec.config import load_yaml
            wts = load_yaml("configs/models/weights.yaml")["weights"]
            need = ("wide_resnet50_2.tv_in1k", "efficientad_teacher_s")
            gone = [wts[k]["local_path"] for k in need if not (PROJECT_ROOT / wts[k]["local_path"]).is_file()]
            add("pretrained networks", "ok" if not gone else "fail", f"{len(need)} files" + (f"; missing {gone}" if gone else " present"),
                "scripts/download_pretrained.sh or scripts/import_models.sh BUNDLE_FOLDER (docs/MODEL_SETUP.md)" if gone else "")
        except Exception as e:  # noqa: BLE001
            add("pretrained networks", "fail", f"{type(e).__name__}: {e}")
        try:
            roots = cfg.acquisition.roots()
        except FileNotFoundError as e:                     # release: the backend cannot start without the PIAD dataset root
            roots = {}
            add("folder root 'piad' (PIAD dataset)", "fail", f"not found: {shown(Path(str(e).split(': ', 1)[1].partition(' - put the')[0]))}",
                "put the dataset at data/PIAD_dataset or set PIAD_DATASET_ROOT (docs/MODEL_SETUP.md)")
        for name, p in roots.items():
            add(f"folder root '{name}'", "ok" if Path(p).is_dir() else "warn", "available" if Path(p).is_dir() else "missing",
                "" if Path(p).is_dir() else ".venv/bin/python scripts/restore_demo_folders.py" if name == "demo" else "check the path")
    demo = PROJECT_ROOT / "data" / "demo"
    mans = sorted(demo.glob("*.manifest.csv")) if demo.is_dir() else []
    if not mans:
        add("demo folders", "fail", "no demo folders (data/demo/*.manifest.csv)", ".venv/bin/python scripts/restore_demo_folders.py")
    for m in mans:
        folder = demo / m.name.removesuffix(".manifest.csv")
        with open(m, newline="") as fh:
            rows = list(csv.DictReader(fh))
        missing = [r["file"] for r in rows if not (folder / r["file"]).is_file()]
        wrong = [r["file"] for r in rows if (folder / r["file"]).is_file() and hashlib.sha256((folder / r["file"]).read_bytes()).hexdigest() != r["sha256"]]
        add(f"demo folder {folder.name}", "ok" if not (missing or wrong) else "fail",
            f"{len(rows)} files" + (f"; missing {missing[:3]}" if missing else "") + (f"; changed {wrong[:3]}" if wrong else ""),
            ".venv/bin/python scripts/restore_demo_folders.py (needs the PIAD dataset)" if missing or wrong else "")
    edge_dev, cloud_dev = _configured_devices(cfg, cloud_config)
    if not (edge_dev.startswith("cuda") or cloud_dev.startswith("cuda")):
        # CPU inference (PIAD_EDGE_DEVICE / PIAD_INFER_DEVICE = cpu, as set by the Windows scripts): no GPU is used, so
        # there is nothing to check on a GPU; the models' memory banks are in RAM instead (measured on the Windows PC).
        add("compute device", "ok", f"CPU inference (edge: {edge_dev}, cloud: {cloud_dev}); no NVIDIA GPU needed")
        gb = _memory_available_gb()
        if gb is not None:
            add("free memory (RAM)", "ok" if gb >= CPU_STACK_RAM_GB else "warn",
                f"{gb:.1f} GB available; the CPU stack (30 PatchCore categories + edge model) needs about "
                f"{CPU_STACK_RAM_GB:.0f} GB", "" if gb >= CPU_STACK_RAM_GB else
                "close other programs (browser tabs, editors) before 'up'; Windows will otherwise page to disk and "
                "inspections get slower")
    elif shutil.which("nvidia-smi"):
        try:
            o = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=5, check=True).stdout.strip().splitlines()[0]
            name, tot, used = [x.strip() for x in o.split(",")]
            free = float(tot) - float(used)
            add("GPU", "ok" if free >= 5000 else "warn", f"{name}: {free:.0f} MiB free of {float(tot):.0f}",
                "" if free >= 5000 else "the stack needs about 4.2 GiB of GPU memory; stop other GPU jobs")
        except Exception as e:  # noqa: BLE001
            add("GPU", "fail", f"nvidia-smi failed: {type(e).__name__}", "check the NVIDIA driver")
    else:
        add("GPU", "fail", "nvidia-smi not found", "the models run on CUDA; check the NVIDIA driver")
    for label, port in (("backend port", app_port), ("cloud service port", cloud_port)):
        add(f"{label} {port}", "ok" if port_free(port) else "fail", "free" if port_free(port) else "in use",
            "" if port_free(port) else f"stop the process using port {port} (scripts/demo.sh status / down) or choose another port")
    du = shutil.disk_usage(PROJECT_ROOT)
    gb = du.free / 1e9
    add("disk space", "ok" if gb >= 10 else ("warn" if gb >= 3 else "fail"), f"{gb:.1f} GB free (about 0.31 MB per inspection on disk, measured)",
        "" if gb >= 10 else "archive old instances (docs/RUN_SYSTEM.md, disk space)")
    return out


# ---------------------------------------------------------------------------------------------------- reset
def reset(instance: str, confirm: str | None) -> dict:
    """Archive (move) ``data/app/<instance>`` so the next start uses a fresh database. Never deletes anything."""
    if re.match(r"^(\d{8}t\d{6}z|run-)", instance or ""):
        raise OpsError("refusing to reset a recorded run instance", "choose your own demo instance name, e.g. demo")
    d = instance_dir(instance)
    if confirm != instance:
        raise OpsError("reset needs explicit confirmation", f"type the instance name: scripts/demo.sh reset {instance} --confirm {instance}")
    pf = pidfile(instance)
    if pf.exists():
        st = json.loads(pf.read_text())
        if alive(st.get("backend_pid")) or alive(st.get("cloud_pid")):
            raise OpsError(f"the stack of instance '{instance}' is running", f"scripts/demo.sh down {instance}")
    if not d.exists():
        return {"instance": instance, "archived": None, "note": "nothing to reset (instance does not exist yet)"}
    archive = app_data() / "_archive"
    archive.mkdir(parents=True, exist_ok=True)
    dst = archive / f"{instance}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    d.rename(dst)                                          # same filesystem: atomic move, nothing deleted
    return {"instance": instance, "archived": shown(dst), "bytes": size,
            "note": "the archive is kept; delete it manually when no longer needed (retention policy)"}


# ---------------------------------------------------------------------------------------------------- up / down / status
def _wait(url: str, ok, proc, timeout_s: float, label: str, progress=None) -> float:
    t0 = time.monotonic()
    last = None
    while time.monotonic() - t0 < timeout_s:
        if proc.poll() is not None:
            raise OpsError(f"the {label} exited during start-up (exit code {proc.returncode})",
                           "see its log (path in the message above); run scripts/demo.sh check")
        try:
            s, b = http_json(url, timeout=2)
            if ok(s, b):
                return time.monotonic() - t0
            if progress and b is not None:
                msg = progress(s, b)
                if msg and msg != last:
                    print(f"  {label}: {msg}", flush=True)
                    last = msg
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.5)
    raise OpsError(f"the {label} was not ready after {timeout_s:.0f} s", "see its log; run scripts/demo.sh check")


LLM_CONFIG = "configs/assistant/llm_server.yaml"
BACKEND_GPU_RESERVE_GIB = 1.5


def llm_checks(llm_port: int, llm_config: str = LLM_CONFIG) -> list[dict]:
    """Checks of the OPTIONAL local language model (Phase 6.8). Problems are warnings: the inspection application runs
    without it (assistant offline mode)."""
    out = []
    try:
        import transformers  # noqa: F401
        ok = True
    except ImportError:
        ok = False
    out.append({"name": "local language model: packages", "status": "ok" if ok else "warn",
                "detail": "transformers installed" if ok else "transformers not installed",
                "fix": "" if ok else ".venv/bin/pip install --require-hashes --no-deps -r requirements-llm.lock.txt"})
    from piad_ec.config import load_yaml
    c = load_yaml(llm_config)
    d = PROJECT_ROOT / c["model"]["dir"]
    missing = [f for f in c["model"]["files"] if not (d / f).is_file()]
    out.append({"name": "local language model: files", "status": "ok" if not missing else "warn",
                "detail": f"{c['model']['id']} at revision {c['model']['revision'][:8]}" + (f"; missing {missing}" if missing else ""),
                "fix": "" if not missing else "download the model (docs/MODEL_SETUP.md, optional Qwen3-4B section)"})
    free = port_free(llm_port)
    out.append({"name": f"language-model port {llm_port}", "status": "ok" if free else "warn", "detail": "free" if free else "in use",
                "fix": "" if free else f"stop the process using port {llm_port} or use --llm-port"})
    return out


def _start_llm(d: Path, env: dict, llm_port: int, llm_config: str, quick: bool) -> tuple:
    """Start the optional language-model server and wait for it; on any problem return (None, reason) - never raise."""
    probs = [r for r in llm_checks(llm_port, llm_config) if r["status"] != "ok"]
    if probs:
        return None, "; ".join(f"{r['name']}: {r['detail']}" for r in probs)
    # the backend (edge model, about 0.5 GiB) starts after the language model: never let the optional model take its memory
    from piad_ec.config import load_yaml
    need = float(load_yaml(llm_config)["limits"].get("gpu_memory_limit_gb") or 10) + BACKEND_GPU_RESERVE_GIB
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10, check=True).stdout.strip().splitlines()[0]
        tot, used = (float(x) for x in o.split(","))
        free_gib = (tot - used) / 1024
    except Exception:  # noqa: BLE001
        free_gib = None
    if free_gib is None or free_gib < need:
        return None, (f"not enough free GPU memory for the language model ({'unknown' if free_gib is None else f'{free_gib:.1f}'} "
                      f"GiB free, {need:.1f} GiB needed incl. {BACKEND_GPU_RESERVE_GIB} GiB kept for the backend)")
    log_ = d / "logs" / "llm_server.out"
    print(f"starting the local language-model server (optional; log {shown(log_)}) ...", flush=True)
    proc = _spawn("llm", ["--config", llm_config, "--port", str(llm_port)] + (["--quick"] if quick else []), env, log_)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 600:
        if proc.poll() is not None:
            return None, f"the language-model server exited during start-up (exit code {proc.returncode}); see {shown(log_)}"
        try:
            s, b = http_json(f"http://127.0.0.1:{llm_port}/health", timeout=2)
            if b and b.get("ready"):
                return proc, round(time.monotonic() - t0, 1)
            if b and b.get("error"):
                _term(proc, 30)
                return None, f"the language model could not be loaded ({b['error']})"
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(1.0)
    _term(proc, 30)
    return None, "the language model was not ready after 600 s"


def up(instance: str = "demo", *, app_port: int = 8000, cloud_port: int = 8001, app_config: str = "configs/app/default.yaml",
       cloud_config: str = "configs/inference_service/cloud.yaml", categories: str | None = None, quick: bool = False,
       cloud_url: str | None = None, extra_env: dict | None = None, llm: bool = False, llm_port: int = 8002,
       llm_config: str = LLM_CONFIG) -> dict:
    d = instance_dir(instance)
    pf = pidfile(instance)
    if pf.exists():
        st = json.loads(pf.read_text())
        if alive(st.get("backend_pid")) or alive(st.get("cloud_pid")):
            raise OpsError(f"instance '{instance}' is already running ({st.get('dashboard_url')})", f"scripts/demo.sh down {instance}")
    results = check(app_config=app_config, cloud_config=cloud_config, app_port=app_port, cloud_port=cloud_port,
                    verify_checkpoints=not quick)
    if cloud_url:                                          # an existing / proxied cloud service: its port is not ours
        results = [r for r in results if r["name"] != f"cloud service port {cloud_port}"]
    fails = [r for r in results if r["status"] == "fail"]
    if fails:
        raise OpsError("pre-start checks failed: " + "; ".join(f"{r['name']}: {r['detail']}" for r in fails),
                       " / ".join(r["fix"] for r in fails if r["fix"]) or "run scripts/demo.sh check")
    (d / "logs").mkdir(parents=True, exist_ok=True)
    (d / "run").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()} | {"HF_HUB_OFFLINE": "1"} | (extra_env or {})
    t0 = time.monotonic()
    svc = None
    surl = cloud_url or f"http://127.0.0.1:{cloud_port}"
    if not cloud_url:
        cmd = ["--config", cloud_config, "--port", str(cloud_port)]
        if categories:
            cmd += ["--categories", categories]
        slog = d / "logs" / "cloud_service.out"
        print(f"starting the cloud PatchCore service (log {shown(slog)}) ...", flush=True)
        svc = _spawn("cloud", cmd, env, slog)
        try:
            t_svc = _wait(f"{surl}/v1/health/ready", lambda s, b: s == 200, svc, 900, "cloud service",
                          lambda s, b: f"{len(b.get('models') or [])} categories ready" + (f", {len(b.get('failed') or [])} failed" if b.get("failed") else ""))
        except OpsError:
            _term(svc, 30)
            raise
    else:
        t_svc = 0.0
    llm_proc, llm_info = None, None
    if llm:                                               # optional: never blocks the inspection application
        llm_proc, llm_info = _start_llm(d, env, llm_port, llm_config, quick)
        if llm_proc is None:
            print(f"  WARNING: local language model not started ({llm_info}); the assistant runs in offline mode", flush=True)
        else:
            from piad_ec.config import load_yaml
            env = {**env, "PIAD_ASSISTANT_PROVIDER": "openai_compatible", "PIAD_ASSISTANT_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
                   "PIAD_ASSISTANT_MODEL": load_yaml(llm_config)["model"]["id"]}
    alog = d / "logs" / "backend.out"
    print(f"starting the backend (log {shown(alog)}) ...", flush=True)
    app = _spawn("backend", ["--config", app_config],
                 {**env, "PIAD_APP_INSTANCE": instance, "PIAD_APP_PORT": str(app_port), "PIAD_CLOUD_URL": surl,
                  "PIAD_APP_DATA_DIR": str(app_data())}, alog)
    base = f"http://127.0.0.1:{app_port}"
    try:
        t_app = _wait(f"{base}/api/v1/health/ready", lambda s, b: s == 200 and (b or {}).get("status") == "ready", app, 300, "backend",
                      lambda s, b: (b or {}).get("status"))
    except OpsError:
        _term(app, 60)
        if llm_proc:
            _term(llm_proc, 30)
        if svc:
            _term(svc, 30)
        raise
    st = {"instance": instance, "backend_pid": app.pid, "cloud_pid": svc.pid if svc else None, "app_port": app_port,
          "app_config": app_config,
          "cloud_port": None if cloud_url else cloud_port, "cloud_config": cloud_config, "categories": categories,
          "llm_pid": llm_proc.pid if llm_proc else None, "llm_port": llm_port if llm_proc else None, "dashboard_url": f"{base}/app/", "started_utc": datetime.now(timezone.utc).isoformat(),
          "startup_s": {"cloud_service": round(t_svc, 1), "llm_server": llm_info if llm_proc else None, "backend": round(t_app, 1),
                        "total": round(time.monotonic() - t0, 1)}}
    pf.write_text(json.dumps(st, indent=1))
    _, models = http_json(f"{base}/api/v1/models")
    _, asst = http_json(f"{base}/api/v1/assistant/status")
    _, sysst = http_json(f"{base}/api/v1/system/status")
    pl = (sysst or {}).get("pipeline") or {}
    st["summary"] = {"edge_models": [f"{m['category_key']}: {m['registry_id']} ({m['status']})" for m in (models or {}).get("edge", [])],
                     "cloud": f"{(models or {}).get('cloud', {}).get('status')} ({len((models or {}).get('cloud', {}).get('models', []))} configured categories)",
                     "routing": [f"{r['category_key']}: {r['policy_id']} ({r['status']})" for r in (models or {}).get("routing", [])],
                     "assistant": f"{(asst or {}).get('mode')} mode" + (f" ({asst.get('reason')})" if (asst or {}).get("reason") else "")
                     + (f" - local model {asst.get('model')}" if (asst or {}).get("mode") == "llm" else "")
                     + (f" - local language model NOT started: {llm_info}" if llm and llm_proc is None else ""),
                     "timing": f"deadline {pl.get('deadline_ms')} ms, cloud wait {pl.get('cloud_timeout_ms')} ms ({app_config})"}
    if categories and not cloud_url:
        st["summary"]["cloud"] += (f"; the cloud service loaded only {categories} (--categories): uncertain items of other"
                                   " categories get no cloud verdict and go to REVIEW")
    return st


def _term(proc_or_pid, timeout: float) -> int | None:
    pid = proc_or_pid if isinstance(proc_or_pid, int) else proc_or_pid.pid
    if not alive(pid):
        return None
    if WINDOWS:                                            # graceful: Ctrl+Break (= SIGTERM on Linux), see _spawn
        if not _win_ctrl_break(pid):
            print(f"  WARNING: could not send Ctrl+Break to process {pid}; it will be stopped after {timeout:.0f} s",
                  flush=True)
    else:
        os.kill(pid, signal.SIGTERM)
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if not isinstance(proc_or_pid, int) and proc_or_pid.poll() is not None:
            return proc_or_pid.returncode
        if not alive(pid):
            return 0
        time.sleep(0.2)
    if WINDOWS:
        _win_terminate(pid)
    else:
        os.kill(pid, signal.SIGKILL)
    return -9


def down(instance: str = "demo", timeout_s: float = 120.0) -> dict:
    pf = pidfile(instance)
    if not pf.exists():
        raise OpsError(f"no running stack recorded for instance '{instance}'", "scripts/demo.sh status " + instance)
    st = json.loads(pf.read_text())
    base = f"http://127.0.0.1:{st['app_port']}"
    active = None
    try:
        _, cur = http_json(f"{base}/api/v1/sessions/current")
        active = (cur or {}).get("session")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    res = {"instance": instance, "active_session_at_stop": None if not active else
           {"session_id": active["session_id"], "source_type": active["source_type"], "state": active["state"]}}
    t0 = time.monotonic()
    res["backend_exit"] = _term(st.get("backend_pid"), timeout_s)        # drains the active session first
    res["backend_stop_s"] = round(time.monotonic() - t0, 1)
    res["killed_backend"] = res["backend_exit"] == -9
    if st.get("llm_pid"):
        res["llm_exit"] = _term(st["llm_pid"], 60)
    if st.get("cloud_pid"):
        res["cloud_exit"] = _term(st["cloud_pid"], 60)
    dbp = instance_dir(instance) / "inspections.sqlite"
    if dbp.exists():
        from piad_ec.service.db import InspectionDB
        db = InspectionDB(dbp)
        try:
            if active:
                row = db.session(active["session_id"])
                res["active_session_after_stop"] = {"state": row["state"], "end_reason": row["end_reason"],
                                                    "processed": (row["counters"].get("counters") or {}).get("processed")}
            res["undecided_inspections"] = db.stats()["undecided"]
        finally:
            db.close()
    pf.unlink(missing_ok=True)
    return res


def status(instance: str = "demo") -> dict:
    pf = pidfile(instance)
    if not pf.exists():
        return {"instance": instance, "running": False}
    st = json.loads(pf.read_text())
    st["backend_alive"], st["cloud_alive"] = alive(st.get("backend_pid")), alive(st.get("cloud_pid"))
    st["llm_alive"] = alive(st.get("llm_pid")) if st.get("llm_pid") else None
    st["running"] = st["backend_alive"]
    if st["backend_alive"]:
        try:
            _, rd = http_json(f"http://127.0.0.1:{st['app_port']}/api/v1/health/ready")
            st["readiness"] = (rd or {}).get("status")
            _, cur = http_json(f"http://127.0.0.1:{st['app_port']}/api/v1/sessions/current")
            s = (cur or {}).get("session")
            st["active_session"] = None if not s else {"session_id": s["session_id"], "source_type": s["source_type"], "state": s["state"]}
        except (urllib.error.URLError, OSError, ValueError) as e:
            st["readiness"] = f"unreachable ({type(e).__name__})"
    return st


def cloud_stop(instance: str = "demo") -> dict:
    """Stop only the cloud PatchCore service of a running stack (a GENUINE outage for the demonstration: uncertain
    items are then held for REVIEW). ``cloud_start`` brings it back."""
    pf = pidfile(instance)
    if not pf.exists():
        raise OpsError(f"no running stack recorded for instance '{instance}'", "scripts/demo.sh up " + instance)
    st = json.loads(pf.read_text())
    if not alive(st.get("cloud_pid")):
        raise OpsError("the cloud service is not running", f"scripts/demo.sh cloud-start {instance}")
    t0 = time.monotonic()
    code = _term(st["cloud_pid"], 60)
    st["cloud_pid"] = None
    pf.write_text(json.dumps(st, indent=1))
    return {"instance": instance, "cloud_exit": code, "stop_s": round(time.monotonic() - t0, 1),
            "note": "uncertain items are now held for REVIEW; the dashboard shows 'cloud: unreachable' within about 2 s"}


def cloud_start(instance: str = "demo") -> dict:
    pf = pidfile(instance)
    if not pf.exists():
        raise OpsError(f"no running stack recorded for instance '{instance}'", "scripts/demo.sh up " + instance)
    st = json.loads(pf.read_text())
    if alive(st.get("cloud_pid")):
        raise OpsError("the cloud service is already running")
    if not st.get("cloud_port"):
        raise OpsError("this stack uses an external cloud service URL; start that service yourself")
    d = instance_dir(instance)
    cmd = ["--config", st.get("cloud_config") or "configs/inference_service/cloud.yaml",
           "--port", str(st["cloud_port"])] + (["--categories", st["categories"]] if st.get("categories") else [])
    print(f"starting the cloud PatchCore service (log {shown(d / 'logs' / 'cloud_service.out')}) ...", flush=True)
    svc = _spawn("cloud", cmd, {**os.environ, "HF_HUB_OFFLINE": "1"}, d / "logs" / "cloud_service.out")
    try:
        t = _wait(f"http://127.0.0.1:{st['cloud_port']}/v1/health/ready", lambda s, b: s == 200, svc, 900, "cloud service")
    except OpsError:
        _term(svc, 30)
        raise
    st["cloud_pid"] = svc.pid
    pf.write_text(json.dumps(st, indent=1))
    return {"instance": instance, "cloud_pid": svc.pid, "startup_s": round(t, 1),
            "note": "the backend reconnects by itself; the dashboard shows 'cloud: reachable' within about 2 s"}


# ---------------------------------------------------------------------------------------------------- validation reports
def validate_session(instance: str, session_id: str) -> dict:
    """Report on one acquisition session from its stored records (camera validation evidence)."""
    from piad_ec.service.db import InspectionDB
    import numpy as np
    db = InspectionDB(instance_dir(instance) / "inspections.sqlite")
    try:
        row = db.session(session_id)
        if row is None:
            raise OpsError(f"no session {session_id} in instance '{instance}'")
        c = (row["counters"] or {}).get("counters") or {}
        items = db.session_item_stats(session_id)["items"]
        caps = sorted(datetime.fromisoformat(i["capture_utc"]) for i in db._rows(
            "SELECT capture_utc FROM items WHERE session_id = ? AND capture_utc IS NOT NULL", (session_id,)))
        gaps = np.diff([t.timestamp() for t in caps]) * 1e3 if len(caps) > 1 else np.array([])
        lat = np.array([i["latency_ms"] for i in items if i["latency_ms"] is not None])
        dims = db._rows("SELECT COUNT(*) AS n FROM items WHERE session_id = ?", (session_id,))[0]["n"]
        src = (row["counters"] or {}).get("source") or {}
        out = {"session_id": session_id, "source_type": row["source_type"], "state": row["state"], "end_reason": row["end_reason"],
               "config": row["config"], "device": src.get("device_label") or src.get("device"),
               "started_utc": row["started_utc"], "stopped_utc": row["stopped_utc"],
               "frames_captured": c.get("captured"), "inspections_stored": dims, "dropped": c.get("dropped"),
               "read_failed": c.get("read_failed"), "frozen_frames": c.get("frozen_frames"), "client_skipped": c.get("client_skipped"),
               "outcomes": c.get("outcomes"), "capture_interval_ms": None if not gaps.size else
               {"median": float(np.median(gaps)), "p95": float(np.percentile(gaps, 95)), "n": int(gaps.size)},
               "decision_latency_ms": None if not lat.size else {"median": float(np.median(lat)), "p95": float(np.percentile(lat, 95)) if lat.size >= 20 else None, "n": int(lat.size)},
               "error": row["error"]}
        out["checks"] = {"frames_received": bool(c.get("captured")),
                         "every_frame_accounted": c.get("captured", 0) == (c.get("processed", 0) + c.get("dropped", 0)
                                                                          + c.get("cancelled", 0) + c.get("submit_failed", 0)),
                         "all_inspections_decided": all(i["outcome"] is not None for i in items),
                         "no_frozen_feed": (c.get("frozen_frames") or 0) == 0}
        return out
    finally:
        db.close()
